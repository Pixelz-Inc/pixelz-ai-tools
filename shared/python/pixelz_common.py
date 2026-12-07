"""HTTP session, redaction, logging, argument parsing and validation shared by the Python CLIs and MCP servers."""
import argparse
import json
import os
import re
import sys
from urllib.parse import quote, quote_plus
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dotenv import load_dotenv

MAX_FILE_SIZE = 2 * 1024 * 1024 * 1024  # 2 GB

def load_env(consumer_file):
    """Load the root .env (PIXELZ_DOTENV_PATH wins), located three levels above the consumer's folder."""
    load_dotenv(os.environ.get('PIXELZ_DOTENV_PATH') or os.path.abspath(os.path.join(os.path.dirname(consumer_file), '../../../.env')))

def is_read_timeout(e):
    """requests reports a timeout while reading the body as ConnectionError(ReadTimeoutError)."""
    import urllib3
    return bool(e.args) and isinstance(e.args[0], urllib3.exceptions.ReadTimeoutError)

def make_session():
    """A requests session that retries idempotent requests on transient failures."""
    # raise_on_status=False: once retries run out, hand back the last response so raise_for_status()
    # reports [HTTP_<status>] (as Node does) instead of an uncategorized RetryError.
    # retry_after_max: the same 60 s ceiling as Node, so a huge Retry-After cannot park a call for hours.
    retry = Retry(total=3, backoff_factor=1, status_forcelist=[429, 502, 503, 504], respect_retry_after_header=True,
                  raise_on_status=False, retry_after_max=60)
    session = requests.Session()
    session.mount('https://', HTTPAdapter(max_retries=retry))
    session.mount('http://', HTTPAdapter(max_retries=retry))
    return session

def make_redactor(env_keys, param_names):
    """Build redact_secrets for one API: the env vars holding its credentials and the param names carrying them.

    The returned function replaces known credential values and bearer tokens in text with <REDACTED>.
    """
    param_pattern = re.compile(r'(' + '|'.join(re.escape(n) for n in param_names) + r')=[^&\s\'"]*', re.IGNORECASE)

    def redact_secrets(text):
        s = str(text)
        for key in env_keys:
            val = os.getenv(key)
            if not val:
                continue
            for variant in {val, quote(val, safe=''), quote_plus(val)}:
                s = s.replace(variant, '<REDACTED>')
        s = param_pattern.sub(r'\1=<REDACTED>', s)
        s = re.sub(r'eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '<REDACTED>', s)
        return s

    return redact_secrets

def make_logger(redact_secrets):
    """Build log(): appends to PIXELZ_LOG_FILE (read when this is called) if set, else does nothing."""
    log_file = os.getenv('PIXELZ_LOG_FILE')

    def log(level, message, data=None):
        if not log_file:
            return
        from datetime import datetime, timezone
        entry = f"[{datetime.now(timezone.utc).isoformat()}] [{level}] {message}"
        if data is not None:
            entry += f" {json.dumps(data, default=str)}"
        # Redacted here, not at call sites: error text can carry a credentialed request URL.
        try:
            with open(log_file, 'a') as f:
                f.write(redact_secrets(entry) + '\n')
        except Exception as err:  # logging must never fail a tool call
            sys.stderr.write(f'Log write failed: {err}\n')

    return log

def validate_id(value, name):
    if not isinstance(value, str) or value == '':
        raise ValueError(f"[VALIDATION_ERROR] {name} is required")
    # fullmatch, not match: `$` would accept a trailing newline.
    if not re.fullmatch(r'[a-zA-Z0-9_\-]+', value):
        raise ValueError(f"[VALIDATION_ERROR] Invalid {name}: contains unexpected characters")

# The Automation API accepts only these image types; the keys double as the upload allowlist.
AUTOMATION_MIME_TYPES = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp'}
AUTOMATION_UPLOAD_EXTENSIONS = tuple(AUTOMATION_MIME_TYPES)
# A best guess at what the Platform API retouches; PIXELZ_UPLOAD_ANY_FILE_TYPE=true bypasses it if wrong.
PLATFORM_UPLOAD_EXTENSIONS = (
    '.jpg', '.jpeg', '.png', '.webp', '.tif', '.tiff', '.psd', '.psb', '.gif', '.bmp', '.heic', '.heif',
    '.dng', '.cr2', '.cr3', '.nef', '.arw', '.raf', '.orf', '.rw2',
)

def resolve_local_file(input_path, allowed_extensions):
    """Validate a local upload source; return (resolved_path, size_in_bytes).

    The extension allowlist is checked before any network call so an agent cannot ship .env or key
    files to a third-party bucket.
    """
    if not os.path.exists(input_path):
        raise Exception(f"[VALIDATION_ERROR] Local file not found: {input_path}")
    resolved = os.path.realpath(input_path)
    if not os.path.isfile(resolved):
        raise Exception(f"[VALIDATION_ERROR] Not a regular file: {input_path}")
    if os.environ.get('PIXELZ_UPLOAD_ANY_FILE_TYPE') != 'true':
        # The resolved path: that is the file (and name) actually uploaded, so a symlink cannot launder an extension.
        ext = os.path.splitext(resolved)[1].lower()
        if ext not in allowed_extensions:
            raise Exception(f'[VALIDATION_ERROR] Unsupported file type "{ext}" for upload. Allowed: {", ".join(allowed_extensions)}.')
    file_size = os.path.getsize(resolved)
    if file_size > MAX_FILE_SIZE:
        raise Exception(f"[VALIDATION_ERROR] File too large ({file_size / (1024**3):.2f} GB). Maximum allowed size is 2 GB.")
    return resolved, file_size

def is_url(input_path):
    return input_path.startswith(('http://', 'https://'))

HEX_COLOR = re.compile(r'#[0-9A-Fa-f]{6}')

# The 17 values of the API's top_crop_location / bottom_crop_location enum.
CROP_LOCATIONS = (
    'eye_higher', 'below_eye', 'btw_eye_and_nose', 'below_nose',
    'between_nose_and_mouth', 'below_mouth', 'below_chin', 'chest',
    'at_elbow_higher', 'at_elbow_lower', 'waist', 'below_buttock',
    'main_body_axis', 'mid_thigh', 'above_knee', 'at_knee', 'below_knee',
)

UPLOAD_UNAVAILABLE = ('[UPLOAD_UNAVAILABLE] HTTP 403: the account may not be enabled for direct file uploads '
                      '(off by default on the Automation API). Provide a publicly accessible image URL instead of a local file path.')

STATUS_ALIASES = {
    'new': '10', 'in production': '60', 'production finished': '70', 'delivered': '80'
}

def resolve_status(value):
    if value is None:
        return value
    lower = str(value).lower()
    return STATUS_ALIASES.get(lower, value)

def _is_zero(value):
    # bool is an int subclass: False == 0 must not count as the API's numeric "no error".
    return value == 0 and not isinstance(value, bool)

def check_api_error(data):
    if isinstance(data, dict):
        code = data.get('ErrorCode')
        if code is not None and code != 'NoError' and not _is_zero(code):
            # Bad credentials arrive as a 200 with this code; tag them as the auth failure they are.
            if code == 'InvalidCustomerInformation':
                raise Exception(f"[AUTH_ERROR] Platform API rejected the credentials: {data.get('Message') or ''}")
            raise Exception(f"[API_ERROR] {code}: {data.get('Message', '')}")

# --- Agent-facing tool results ---
# Guidance that depends on the outcome travels in the result (next_step) rather than in every
# tool description, and results are compact JSON: indentation is pure token cost to an agent.
# The Node twin in pixelz-common.js must produce the same text (tests/node/platform/toolResults.test.ts compares them; an API
# float like 100.0 is the one known difference: Python keeps the .0).

_NO_LOOP = 'never call it in a loop'
_JOB_QUEUED = f'Job queued. Most jobs finish in 30-60 seconds: check it once with get_job_status, after other work or when the user asks; {_NO_LOOP}.'
_JOB_PENDING = f'Still processing. Tell the user, and check again with get_job_status after other work or when the user asks; {_NO_LOOP}.'
_JOB_DONE = 'Done: result.result_image_url is the output. It is a temporary URL, so download it if the user wants to keep it.'
_JOB_DONE_TRIMAP = f'{_JOB_DONE} To use the trimap, pass that URL as trimapUrl to remove_background or create_mask.'
_JOB_FAILED = 'The job failed. Tell the user and ask before resubmitting: a resubmission is a new billable job.'
_ORDER_CREATED = f'Order created. Manual retouching takes hours, not seconds: track it with get_image_status(imageTicket) when the user asks; {_NO_LOOP}.'
_IMAGE_IN_PROGRESS = f'In production. Check again with get_image_status when the user asks; {_NO_LOOP}.'
_IMAGE_FINISHED = 'Finished: FinalImagesURL lists the retouched file(s).'
_IMAGE_NEEDS_USER = {
    12: 'Pixelz could not download the source image. Tell the user (the image URL must be publicly reachable) and ask before resubmitting.',
    90: 'Rejected by Pixelz. Tell the user and ask how to proceed; do not resubmit on your own.',
    95: 'Pixelz is waiting for a reply from the user before work can continue. Tell the user.',
}
_IMAGE_IN_PROGRESS_CODES = {10, 20, 30, 40, 60, 62, 64, 66}
_IMAGE_DELIVERY_FAILED_CODES = {72, 74, 76, 78}
_IMAGE_DELIVERY_FAILED = 'Delivery of the finished image failed. Tell the user.'
# The Platform API's documented page size when imagesPerPage is not given.
_DEFAULT_PAGE_SIZE = 10

def automation_next_step(data):
    if not isinstance(data, dict):
        return None
    status = data.get('status')
    name = status.get('status_name') if isinstance(status, dict) else None
    if name in ('Created', 'ReadyForProcess', 'Processing'):
        return _JOB_PENDING
    if name in ('Completed', 'Delivered'):
        return _JOB_DONE_TRIMAP if data.get('job_type') == 'CreateTrimap' else _JOB_DONE
    if name == 'Failed':
        return _JOB_FAILED
    if name is None and data.get('job_id') is not None:
        return _JOB_QUEUED
    return None

def _as_int(value):
    if isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else None

def platform_next_step(tool, data, args=None):
    if not isinstance(data, dict):
        return None
    args = args or {}
    if tool in ('upload_image', 'white_glove_service', 'stack_image'):
        return _ORDER_CREATED if data.get('ImageTicket') else None
    if tool == 'get_image_status':
        s = data.get('ImageStatus')
        if not isinstance(s, dict):
            return None
        code = _as_int(s.get('StatusId'))
        if code in _IMAGE_NEEDS_USER:
            return _IMAGE_NEEDS_USER[code]
        if code in _IMAGE_DELIVERY_FAILED_CODES:
            return _IMAGE_DELIVERY_FAILED
        final = s.get('FinalImagesURL')
        if code in (70, 80) or (isinstance(final, list) and final):
            return _IMAGE_FINISHED
        if code in _IMAGE_IN_PROGRESS_CODES:
            return _IMAGE_IN_PROGRESS
        return None
    if tool == 'list_images':
        images = data.get('Images')
        per_page = args.get('imagesPerPage')
        per_page = _DEFAULT_PAGE_SIZE if per_page is None else per_page
        if isinstance(images, list) and images and len(images) >= per_page:
            page = args.get('page')
            next_page = (1 if page is None else page) + 1
            next_page = int(next_page) if float(next_page).is_integer() else next_page
            return f'This page is full, so more images may match: call list_images again with page={next_page} if needed.'
    return None

def tool_result_text(data, next_step=None):
    """The text of a successful tool result: compact JSON without the Platform's no-error
    envelope, plus next_step when there is outcome-specific guidance."""
    out = data
    if isinstance(data, dict):
        out = dict(data)
        if out.get('ErrorCode') == 'NoError' or ('ErrorCode' in out and _is_zero(out['ErrorCode'])):
            del out['ErrorCode']
        if 'Message' in out and out['Message'] in ('', None):
            del out['Message']
        if next_step:
            out['next_step'] = next_step
    # Separators and ensure_ascii match JSON.stringify, so both languages emit the same text.
    return json.dumps(out, separators=(',', ':'), ensure_ascii=False)

def recovery_hint(message, credential_vars, sync=False):
    """Recovery advice for a tagged error message, or '' when the message already says what to do.
    The credential advice must never invite the user to paste a key into the chat: agents
    never see keys, and that is a product promise."""
    m = re.match(r'\[([A-Z0-9_]+)\]', message)
    if not m:
        return ''
    tag = m.group(1)
    if tag in ('AUTH_ERROR', 'HTTP_401'):
        return (f'The credentials are missing or were rejected. Ask the user to check {credential_vars} in the Pixelz .env file, '
                'then restart the MCP server. Never ask the user to paste a key into the chat.')
    if tag == 'HTTP_403':
        return (f'Access denied. The credentials may be wrong, or the account may lack access to this operation: ask the user to check '
                f'{credential_vars} in the Pixelz .env file or contact Pixelz support. Never ask the user to paste a key into the chat.')
    if tag == 'HTTP_404':
        return 'Not found. Check the ID you passed is one returned by an earlier result (jobId, imageTicket, templateId); do not guess IDs.'
    if tag == 'HTTP_429':
        return 'Rate limited. Wait before calling again.'
    if re.fullmatch(r'HTTP_5\d\d', tag):
        return ('Pixelz service error. Try again later. If this was a billable submission, ask the user before resubmitting: '
                'the first attempt may have been created.')
    if tag == 'TIMEOUT':
        return ('Synchronous processing timed out. Retry without sync: async mode returns a job_id immediately.' if sync
                else 'The request may still have completed on the server. If this was a billable submission, ask the user before resubmitting.')
    if tag == 'NETWORK_ERROR':
        return 'Could not reach the Pixelz API. Check the internet connection or proxy, then retry.'
    return ''

def with_recovery_hint(message, credential_vars, sync=False):
    hint = recovery_hint(message, credential_vars, sync)
    return f'{message}\nNext step: {hint}' if hint else message

def parse_platform_presign(body):
    """Validate a Platform RequestPresignUrls response; return its first upload target ({'UploadUrl', 'DownloadUrl', ...})."""
    # Documented shape is {"ErrorCode": "NoError", "Message": "", "PostingUrls": [...]}. ErrorCode
    # is always present, so only a value other than NoError is a failure.
    code = body.get('ErrorCode') if isinstance(body, dict) else None
    if code not in (None, 'NoError', 0):
        if code == 'InvalidCustomerInformation':
            raise Exception(f"[AUTH_ERROR] Platform API rejected the credentials: {body.get('Message', '')}")
        raise Exception(
            f"[PRESIGN_UNAVAILABLE] {code}: {body.get('Message') or 'Presigned URL request failed'}. "
            "The account may not be enabled for direct file uploads. "
            "Provide a publicly accessible image URL instead of a local file path."
        )
    # A bare list is still accepted, as this code originally assumed that shape.
    posting_urls = body.get('PostingUrls') if isinstance(body, dict) else body
    if not isinstance(posting_urls, list) or not posting_urls:
        raise Exception("RequestPresignUrls returned an unexpected response.")
    return posting_urls[0]

def read_repo_version(consumer_file):
    """The repo-root package.json (three levels above the consumer's folder) is the single version source; a missing file must not stop the server."""
    try:
        with open(os.path.join(os.path.dirname(consumer_file), '../../../package.json'), encoding='utf-8') as f:
            return json.load(f).get('version') or '0.0.0'
    except Exception:
        return '0.0.0'

def validate_required_str(value, name):
    if not value or not str(value).strip():
        raise ValueError(f"{name}: must be a non-empty string")

def validate_hex_color(value, name):
    if value is not None and not HEX_COLOR.fullmatch(value):
        raise ValueError(f"{name}: must be a hex color like #FFFFFF")

# --- Command-line parsing (argparse) ---------------------------------------------------------
# Usage errors are reported as a categorised "[VALIDATION_ERROR] <command>: <message>" line with
# exit code 1, the same line and code the Node CLI produces. Only an unknown command exits 2.

class CliParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        # Abbreviated flags (--feat for --feather) are rejected by the Node CLI, so reject them here too.
        kwargs.setdefault('allow_abbrev', False)
        super().__init__(*args, **kwargs)

    def error(self, message):
        command = self.prog.split()[-1]
        required = re.match(r'the following arguments are required: (.+)', message)
        if required:
            names = [n if n.startswith('-') else f'<{n}>' for n in required.group(1).split(', ')]
            message = f"{command} requires {', '.join(names)}"
        else:
            message = f"{command}: {message}"
        print(f"[VALIDATION_ERROR] {message}", file=sys.stderr)
        sys.exit(1)

class RootParser(CliParser):
    def error(self, message):
        invalid = re.match(r"argument command: invalid choice: '?(.+?)'? \(choose from", message)
        if invalid:
            self.unknown_command(invalid.group(1))
        super().error(message)

    def unknown_command(self, name):
        # stderr and non-zero, so an agent cannot mistake the usage text for a successful result.
        print(f"[VALIDATION_ERROR] unknown command '{name}'\n", file=sys.stderr)
        self.print_help(sys.stderr)
        sys.exit(2)

def parse_cli_args(parser):
    """Parse sys.argv with a RootParser; returns None after printing help when no command was given."""
    args, extras = parser.parse_known_args()
    if not args.command:
        if extras:
            parser.unknown_command(extras[0])
        parser.print_help()
        return None
    if extras:
        CliParser(prog=args.command).error(f"unrecognized arguments: {' '.join(extras)}")
    return args

def int_arg(value):
    if not re.fullmatch(r'\s*[+-]?\d+\s*', value):
        raise argparse.ArgumentTypeError(f"invalid int value: '{value}'")
    return int(value)

_FLOAT_PATTERN = re.compile(r'\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?\s*')

def float_arg(value):
    # Finite only: argparse's float() also takes nan/inf, which json.dumps would send as invalid JSON.
    if not _FLOAT_PATTERN.fullmatch(value) or float(value) in (float('inf'), float('-inf')):
        raise argparse.ArgumentTypeError(f"invalid float value: '{value}'")
    return float(value)

def true_false_arg(value):
    if value not in ('true', 'false'):
        raise argparse.ArgumentTypeError(f"invalid choice: '{value}' (choose from 'true', 'false')")
    return value
