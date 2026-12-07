import os
import sys
import json
import re
import requests
from typing import Annotated
from pydantic import Field
from mcp.server.mcpserver import MCPServer
from mcp.server.caching import CacheHint
from mcp.types import ToolAnnotations
# Raised (not returned) so the result carries isError: true, as the Node servers' do; the SDK
# passes a ToolError's message through, where any other exception becomes 'Error executing tool'.
from mcp.server.mcpserver.exceptions import ToolError

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../shared/python')))
import pixelz_common
from pixelz_common import (
    validate_id, is_read_timeout as _is_read_timeout, is_url, check_api_error, resolve_status as _resolve_status,
    validate_required_str as _validate_required_str, validate_hex_color as _validate_hex_color,
    tool_result_text, platform_next_step, with_recovery_hint)

pixelz_common.load_env(__file__)

def _read_repo_version():
    return pixelz_common.read_repo_version(__file__)

# The tool list is static and carries no per-account data, so clients can cache it and
# shared intermediaries may too (SEP-2549). Mirrors the Node server's cacheHints.
mcp = MCPServer(
    "pixelz-platform-mcp",
    version=_read_repo_version(),
    cache_hints={"tools/list": CacheHint(ttl_ms=3_600_000, scope="public")},
)

# MCP tool annotations (hints for clients deciding whether to ask the user before a call).
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
CREATES_ORDER = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)
BASE_URL = 'https://api.pixelz.com/REST.svc/JSON'
REQUEST_TIMEOUT = 90
CREDENTIAL_VARS = 'PIXELZ_PLATFORM_EMAIL and PIXELZ_PLATFORM_API_KEY'

_session = pixelz_common.make_session()

# Credentials are matched in raw AND percent-encoded form: requests echoes the whole
# request URL in ConnectionError text, and Platform auth travels as query params, so a
# key containing + / = @ appears encoded there and a literal match silently misses it.
# The param-name pass is the backstop for any encoding these variants don't anticipate.
redact_secrets = pixelz_common.make_redactor(
    ('PIXELZ_PLATFORM_API_KEY', 'PIXELZ_PLATFORM_EMAIL'), ('contactAPIkey', 'contactEmail'))
log = pixelz_common.make_logger(redact_secrets)

def get_auth():
    email = os.getenv('PIXELZ_PLATFORM_EMAIL')
    api_key = os.getenv('PIXELZ_PLATFORM_API_KEY')
    if not email or not api_key:
        raise ValueError("[AUTH_ERROR] Missing PIXELZ_PLATFORM_EMAIL or PIXELZ_PLATFORM_API_KEY in .env")
    return {'contactEmail': email, 'contactAPIkey': api_key}

def _checked(response):
    """Raise on a non-2xx status, then decode JSON.

    check_api_error() only inspects the body's ErrorCode, so without this an HTTP 4xx/5xx
    whose body carries no ErrorCode was handed to the agent as a successful result — and
    _format_error's HTTPError branch could never fire for a tool call.
    """
    response.raise_for_status()
    return response.json()

def ensure_url(input_path):
    if not input_path: return None
    if is_url(input_path): return input_path
    resolved, file_size = pixelz_common.resolve_local_file(input_path, pixelz_common.PLATFORM_UPLOAD_EXTENSIONS)
    auth = get_auth()
    file_name = os.path.basename(resolved)
    log('info', 'Requesting presigned URL', {'fileName': file_name})
    r = _session.post(f"{BASE_URL}/RequestPresignUrls", json={**auth, 'imageNames': [file_name]}, timeout=REQUEST_TIMEOUT)
    r.raise_for_status()
    target = pixelz_common.parse_platform_presign(r.json())
    log('info', 'Uploading file to S3', {'fileName': file_name, 'size': file_size})
    with open(resolved, 'rb') as f:
        r_put = _session.put(target['UploadUrl'], data=f, headers={'Content-Type': 'application/octet-stream'}, timeout=REQUEST_TIMEOUT)
        # Without this the DownloadUrl is returned for an object that was never stored,
        # and the retouching job is created against a missing file.
        r_put.raise_for_status()
    return target['DownloadUrl']

def _format_error(tool_name, e):
    """Format errors with categorized prefixes matching Node.js MCP parity."""
    if isinstance(e, requests.exceptions.Timeout):
        msg = f"[TIMEOUT] Request timed out after {REQUEST_TIMEOUT} seconds"
    elif isinstance(e, requests.exceptions.ConnectionError):
        msg = (f"[TIMEOUT] Request timed out after {REQUEST_TIMEOUT} seconds" if _is_read_timeout(e)
               else f"[NETWORK_ERROR] {e}")
    elif isinstance(e, requests.exceptions.HTTPError) and e.response is not None:
        status = e.response.status_code
        try:
            body = e.response.json()
            msg = f"[HTTP_{status}] {json.dumps(body)}"
        except Exception:
            msg = f"[HTTP_{status}] {e.response.text}"
    elif isinstance(e, requests.exceptions.JSONDecodeError):
        # A 2xx that is not JSON is a proxy or login page, not a bad argument.
        msg = f"[API_ERROR] Expected a JSON response: {e}"
    elif isinstance(e, ValueError) and not re.match(r'\[[A-Z0-9_]+\]', str(e)):
        msg = f"[VALIDATION_ERROR] {e}"
    else:
        msg = str(e)
    msg = with_recovery_hint(msg, CREDENTIAL_VARS)
    # Redaction runs last, over the hint too.
    msg = redact_secrets(msg)
    log('error', f'{tool_name} failed', {'error': msg})
    # No "Error: " prefix: the SDK already reports a ToolError as "Error executing tool <name>: ...".
    return msg

def _validate_one_of(value, name, allowed):
    if value is not None and value not in allowed:
        raise ValueError(f"{name}: must be one of {', '.join(allowed)}")

# structured_output=False on every tool: with `-> str` the SDK would otherwise advertise an
# outputSchema and repeat the whole payload as one escaped string in structuredContent, which
# the Node servers never send.

# Descriptions are shared word for word with the Node server; tests/node/platform/toolParity.test.ts compares them.
IMAGE_PATH_DESC = "Local file path (image files only; uploaded automatically) or public URL of the image."
TICKET_DESC = "ImageTicket GUID returned by upload_image, white_glove_service or stack_image."
OWN_ID_DESC = "Your own ID for the image (the customerImageId given at upload)."
CALLBACK_DESC = "Webhook URL called when the image is processed."
CUSTOMER_IMAGE_ID_DESC = "Your own ID for this image; Pixelz returns it in webhooks."
PRODUCT_ID_DESC = "Groups images of the same product into one package, so Pixelz keeps their quality consistent."
FOLDER_DESC = "Folder name passed to Pixelz, for workflows triggered by folder."
DEADLINE_DESC = "Deadline in UTC as yyyy-MM-dd HH:mm:ss; at least the account's minimum deadline (default 24 hours) in the future."
MARKUP_DESC = "Public URL of a copy of the image annotated to show the editor what is needed."
COLOR_REFERENCE_DESC = "Public URL of a reference image or swatch for colour matching."
TEMPLATE_ID_DESC = "Numeric specification ID. Use list_templates to find the right one."
PAGE_DESC = "Page number, starting at 1 (default 1)."
STATUS_FILTER_DESC = "Numeric status code (see get_image_status), or an alias: new, in production, production finished, delivered."
DATE_DESC = "Date as YYYY-MM-DD."

def _desc(text):
    return Field(description=text)

def _extra_image(n):
    return Field(description=f"Public URL of the {n} source image, for combining images.")

ImagePath = Annotated[str, _desc(IMAGE_PATH_DESC)]
Ticket = Annotated[str, _desc(TICKET_DESC)]
OwnId = Annotated[str, _desc(OWN_ID_DESC)]
Callback = Annotated[str, _desc(CALLBACK_DESC)]
CustomerImageId = Annotated[str, _desc(CUSTOMER_IMAGE_ID_DESC)]
ProductId = Annotated[str, _desc(PRODUCT_ID_DESC)]
Folder = Annotated[str, _desc(FOLDER_DESC)]
Deadline = Annotated[str, _desc(DEADLINE_DESC)]
Markup = Annotated[str, _desc(MARKUP_DESC)]
ColorReference = Annotated[str, _desc(COLOR_REFERENCE_DESC)]
TemplateId = Annotated[str, _desc(TEMPLATE_ID_DESC)]
Page = Annotated[int, _desc(PAGE_DESC)]
DateStr = Annotated[str, _desc(DATE_DESC)]
StatusFilter = Annotated[str, _desc(f"Only images with this status. {STATUS_FILTER_DESC}")]
ImageURL2 = Annotated[str, _extra_image("2nd")]
ImageURL3 = Annotated[str, _extra_image("3rd")]
ImageURL4 = Annotated[str, _extra_image("4th")]
ImageURL5 = Annotated[str, _extra_image("5th")]

SORT_BY_VALUES = ("id", "date", "status")
IS_DESCENDING_VALUES = ("true", "false")

@mcp.tool(annotations=READ_ONLY, structured_output=False)
def list_templates() -> str:
    """List all retouching specification templates available in the Pixelz account. Call this first to discover the templateId required for upload_image."""
    try:
        log('info', 'Tool called: list_templates')
        data = _checked(_session.get(f"{BASE_URL}/Templates", params=get_auth(), timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('list_templates', data))
    except Exception as e:
        raise ToolError(_format_error('list_templates', e)) from e

@mcp.tool(annotations=READ_ONLY, structured_output=False)
def get_template_detail(templateId: Annotated[str, _desc("Numeric template ID from list_templates.")]) -> str:
    """Get the full technical configuration of a specific Pixelz template, including output format, background type, margins, alignment, and price per image."""
    try:
        _validate_required_str(templateId, 'templateId')
        validate_id(templateId, 'templateId')
        log('info', 'Tool called: get_template_detail', {'templateId': templateId})
        data = _checked(_session.get(f"{BASE_URL}/Template/{templateId}", params=get_auth(), timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('get_template_detail', data))
    except Exception as e:
        raise ToolError(_format_error('get_template_detail', e)) from e

@mcp.tool(annotations=CREATES_ORDER, structured_output=False)
def upload_image(imagePath: ImagePath, templateId: TemplateId, customerImageId: CustomerImageId = None, productId: ProductId = None,
                 imageCallbackURL: Callback = None, comment: Annotated[str, _desc("Instructions for the retouching expert.")] = None, markupImageUrl: Markup = None,
                 customerFolder: Folder = None, imageDeadlineDateTimeUTC: Deadline = None,
                 imageURL2: ImageURL2 = None, imageURL3: ImageURL3 = None, imageURL4: ImageURL4 = None, imageURL5: ImageURL5 = None,
                 colorReferenceFileURL: ColorReference = None,
                 swatchImageURL: Annotated[str, _desc("Colour change: public URL of a swatch image showing the target colour.")] = None,
                 swatchColorCode: Annotated[str, _desc("Colour change: target colour as a hex code like #FFFFFF.")] = None,
                 markerX: Annotated[int, _desc("Colour change: horizontal pixel position on the image where the change applies.")] = None,
                 markerY: Annotated[int, _desc("Colour change: vertical pixel position on the image where the change applies.")] = None,
                 outputFileName: Annotated[str, _desc("Colour change: file name of the output image.")] = None,
                 customerImageColorID: Annotated[str, _desc("Colour change: your own ID for this colour version; Pixelz returns it in webhooks.")] = None,
                 colorwayIds: Annotated[list[int], _desc("Colour library IDs returned by add_color_library.")] = None) -> str:
    """Submit an image for professional manual retouching on the Pixelz Platform. Creates a billable retouching order. Accepts a local image file (uploaded automatically) or a public URL. Returns an ImageTicket GUID; use get_image_status to track progress."""
    try:
        _validate_required_str(imagePath, 'imagePath')
        _validate_required_str(templateId, 'templateId')
        _validate_hex_color(swatchColorCode, 'swatchColorCode')
        log('info', 'Tool called: upload_image', {'templateId': templateId})
        url = ensure_url(imagePath)
        payload = {k: v for k, v in {
            **get_auth(), 'imageURL': url, 'templateId': templateId,
            'customerImageId': customerImageId, 'productId': productId,
            'imageCallbackURL': imageCallbackURL, 'comment': comment,
            'markupImageUrl': markupImageUrl, 'customerFolder': customerFolder,
            'imageDeadlineDateTimeUTC': imageDeadlineDateTimeUTC,
            'imageURL2': imageURL2, 'imageURL3': imageURL3,
            'imageURL4': imageURL4, 'imageURL5': imageURL5,
            'colorReferenceFileURL': colorReferenceFileURL,
            'swatchImageURL': swatchImageURL, 'swatchColorCode': swatchColorCode,
            'markerX': markerX, 'markerY': markerY,
            'outputFileName': outputFileName, 'customerImageColorID': customerImageColorID,
            'colorwayIds': colorwayIds
        }.items() if v is not None}
        data = _checked(_session.post(f"{BASE_URL}/Image", json=payload, timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('upload_image', data))
    except Exception as e:
        raise ToolError(_format_error('upload_image', e)) from e

@mcp.tool(annotations=CREATES_ORDER, structured_output=False)
def white_glove_service(imagePath: ImagePath, comment: Annotated[str, _desc("Instructions or context for the specialist.")] = None, markupImageUrl: Markup = None,
                        imageURL2: ImageURL2 = None, imageURL3: ImageURL3 = None, imageURL4: ImageURL4 = None, imageURL5: ImageURL5 = None,
                        colorReferenceFileURL: ColorReference = None,
                        customerImageId: CustomerImageId = None, productId: ProductId = None,
                        customerFolder: Folder = None, imageCallbackURL: Callback = None) -> str:
    """Submit an image for retouching when you don't know which template to use. A Pixelz specialist manually reviews and selects the best settings. Creates a billable retouching order. Accepts a local image file (uploaded automatically) or a public URL."""
    try:
        _validate_required_str(imagePath, 'imagePath')
        log('info', 'Tool called: white_glove_service')
        url = ensure_url(imagePath)
        payload = {k: v for k, v in {
            **get_auth(), 'imageURL': url, 'comment': comment,
            'markupImageUrl': markupImageUrl, 'imageURL2': imageURL2, 'imageURL3': imageURL3,
            'imageURL4': imageURL4, 'imageURL5': imageURL5, 'colorReferenceFileURL': colorReferenceFileURL,
            'customerImageId': customerImageId, 'productId': productId, 'customerFolder': customerFolder,
            'imageCallbackURL': imageCallbackURL
        }.items() if v is not None}
        data = _checked(_session.post(f"{BASE_URL}/WhiteGloveService", json=payload, timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('white_glove_service', data))
    except Exception as e:
        raise ToolError(_format_error('white_glove_service', e)) from e

@mcp.tool(annotations=CREATES_ORDER, structured_output=False)
def stack_image(imagePath: ImagePath, templateId: TemplateId = None, customerImageId: CustomerImageId = None,
                productId: Annotated[str, _desc("Must be identical across all parts of the same stack.")] = None, customerFolder: Folder = None, imageCallbackURL: Callback = None,
                imageDeadlineDateTimeUTC: Deadline = None) -> str:
    """Submit one part of a multi-image stack (e.g. different angles of the same product). All parts must share the same productId and be submitted within 5 minutes of each other. Creates a billable retouching order."""
    try:
        _validate_required_str(imagePath, 'imagePath')
        log('info', 'Tool called: stack_image', {'templateId': templateId} if templateId else None)
        url = ensure_url(imagePath)
        payload = {k: v for k, v in {
            **get_auth(), 'imageURL': url, 'templateId': templateId,
            'customerImageId': customerImageId, 'productId': productId,
            'customerFolder': customerFolder, 'imageCallbackURL': imageCallbackURL,
            'imageDeadlineDateTimeUTC': imageDeadlineDateTimeUTC
        }.items() if v is not None}
        data = _checked(_session.post(f"{BASE_URL}/StackImage", json=payload, timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('stack_image', data))
    except Exception as e:
        raise ToolError(_format_error('stack_image', e)) from e

@mcp.tool(annotations=READ_ONLY, structured_output=False)
def get_image_status(imageTicket: Ticket, customerImageId: OwnId = None) -> str:
    """Get the processing status of an image. The result carries StatusId, StatusName and FinalImagesURL, and its next_step says what to do. Status codes (also used by the list_images and count_images filters): 10 new, 12 download failed, 20 awaiting payment (deprecated), 30 ready for production, 40 returned for production, 60 in production, 62 assigned to editor, 64 downloaded by editor, 66 quality assurance, 70 finished (ready for download), 72/74/76 delivery attempt 1/2/3 failed, 78 delivery failed, 80 delivered, 90 rejected by Pixelz, 95 awaiting your reply, 100 closed, 0 deleted by user, 999 deleted by cleanup."""
    try:
        _validate_required_str(imageTicket, 'imageTicket')
        validate_id(imageTicket, 'imageTicket')
        log('info', 'Tool called: get_image_status', {'imageTicket': imageTicket})
        params = {**get_auth(), 'customerImageId': customerImageId}
        data = _checked(_session.get(f"{BASE_URL}/Image/{imageTicket}", params={k: v for k, v in params.items() if v is not None}, timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('get_image_status', data))
    except Exception as e:
        raise ToolError(_format_error('get_image_status', e)) from e

@mcp.tool(annotations=READ_ONLY, structured_output=False)
def list_images(imageStatus: StatusFilter = None,
                excludeImageStatus: Annotated[str, _desc(f"Leave out images with this status. {STATUS_FILTER_DESC}")] = None,
                productId: Annotated[str, _desc("Only images with this productId.")] = None,
                fromDate: DateStr = None, toDate: DateStr = None, page: Page = None,
                imagesPerPage: Annotated[int, Field(description="Images per page (default 10, max 100).", json_schema_extra={"maximum": 100})] = None,
                # json_schema_extra advertises the enum without pydantic rejecting first, so the check below keeps the [VALIDATION_ERROR] contract.
                sortBy: Annotated[str, Field(description="Field to sort by.", json_schema_extra={"enum": list(SORT_BY_VALUES)})] = None,
                isDescending: Annotated[str, Field(description='"true" sorts in descending order.', json_schema_extra={"enum": list(IS_DESCENDING_VALUES)})] = None) -> str:
    """Search and list images in the account with optional filters. Returns ticket IDs, statuses, and dates, one page at a time."""
    try:
        if imagesPerPage is not None and imagesPerPage > 100:
            raise ValueError("imagesPerPage: must be <= 100")
        _validate_one_of(sortBy, 'sortBy', SORT_BY_VALUES)
        _validate_one_of(isDescending, 'isDescending', IS_DESCENDING_VALUES)
        log('info', 'Tool called: list_images')
        imageStatus = _resolve_status(imageStatus)
        excludeImageStatus = _resolve_status(excludeImageStatus)
        params = {k: v for k, v in {
            **get_auth(), 'imageStatus': imageStatus, 'excludeImageStatus': excludeImageStatus,
            'productId': productId, 'fromDate': fromDate, 'toDate': toDate,
            'page': page, 'imagesPerPage': imagesPerPage, 'sortBy': sortBy, 'isDescending': isDescending
        }.items() if v is not None}
        data = _checked(_session.get(f"{BASE_URL}/Images", params=params, timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('list_images', data, {'page': page, 'imagesPerPage': imagesPerPage}))
    except Exception as e:
        raise ToolError(_format_error('list_images', e)) from e

@mcp.tool(annotations=READ_ONLY, structured_output=False)
def count_images(imageStatus: StatusFilter = None, fromDate: DateStr = None, toDate: DateStr = None) -> str:
    """Get a count of images matching the given filters. Faster than list_images when you only need a total number."""
    try:
        log('info', 'Tool called: count_images')
        imageStatus = _resolve_status(imageStatus)
        params = {k: v for k, v in {**get_auth(), 'imageStatus': imageStatus, 'fromDate': fromDate, 'toDate': toDate}.items() if v is not None}
        data = _checked(_session.get(f"{BASE_URL}/Images/Count", params=params, timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('count_images', data))
    except Exception as e:
        raise ToolError(_format_error('count_images', e)) from e

@mcp.tool(annotations=READ_ONLY, structured_output=False)
def list_product_ids(page: Page = None, perPage: Annotated[int, _desc("Product IDs per page (default 10, max 100).")] = None) -> str:
    """List product IDs with completion statistics (TodoCount vs DoneCount). Useful for tracking whether an entire product batch has been fully retouched."""
    try:
        log('info', 'Tool called: list_product_ids')
        params = {k: v for k, v in {**get_auth(), 'page': page, 'productIdsPerPage': perPage}.items() if v is not None}
        data = _checked(_session.get(f"{BASE_URL}/ProductIds", params=params, timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('list_product_ids', data))
    except Exception as e:
        raise ToolError(_format_error('list_product_ids', e)) from e

@mcp.tool(annotations=DESTRUCTIVE, structured_output=False)
def delete_image(imageTicket: Annotated[str, _desc(f'{TICKET_DESC} To identify the image by customerImageId instead, pass "nonticket".')], customerImageId: OwnId = None) -> str:
    """Cancel and delete an image processing request. Only possible before the image enters production (status < 60). Confirm the ticket with the user before calling."""
    try:
        _validate_required_str(imageTicket, 'imageTicket')
        validate_id(imageTicket, 'imageTicket')
        log('info', 'Tool called: delete_image', {'imageTicket': imageTicket})
        # customerImageId is what the API needs to delete a 'nonticket' image.
        payload = {**get_auth(), **({'customerImageId': customerImageId} if customerImageId else {})}
        data = _checked(_session.delete(f"{BASE_URL}/Image/{imageTicket}", json=payload, timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('delete_image', data))
    except Exception as e:
        raise ToolError(_format_error('delete_image', e)) from e

@mcp.tool(annotations=CREATES_ORDER, structured_output=False)
def reject_image(imageTicket: Ticket, comment: Annotated[str, _desc("Clear description of what needs fixing; sent directly to the retouching expert.")],
                 markupImageUrl: Annotated[str, _desc("Public URL of an annotated image showing exactly what needs correcting.")] = None, customerImageId: OwnId = None) -> str:
    """Request a correction (redo) for a delivered image. Only valid when status is 80 (Delivered). The image re-enters the production queue at no extra charge."""
    try:
        _validate_required_str(imageTicket, 'imageTicket')
        _validate_required_str(comment, 'comment')
        validate_id(imageTicket, 'imageTicket')
        log('info', 'Tool called: reject_image', {'imageTicket': imageTicket})
        # The documented REJECT payload repeats imageTicket alongside the path segment.
        payload = {k: v for k, v in {**get_auth(), 'imageTicket': imageTicket, 'comment': comment, 'markupImageUrl': markupImageUrl, 'customerImageId': customerImageId}.items() if v is not None}
        data = _checked(_session.put(f"{BASE_URL}/Image/Reject/{imageTicket}", json=payload, timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('reject_image', data))
    except Exception as e:
        raise ToolError(_format_error('reject_image', e)) from e

@mcp.tool(annotations=READ_ONLY, structured_output=False)
def get_contact() -> str:
    """Retrieve account profile information including company details and current credit balance (ContactAccountBalance and Currency)."""
    try:
        log('info', 'Tool called: get_contact')
        data = _checked(_session.get(f"{BASE_URL}/Contact", params=get_auth(), timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('get_contact', data))
    except Exception as e:
        raise ToolError(_format_error('get_contact', e)) from e

@mcp.tool(annotations=READ_ONLY, structured_output=False)
def get_invoices(fromDate: DateStr = None, toDate: DateStr = None,
                 page: Annotated[int, _desc("Page number, starting at 1 (default 1); 50 invoices per page.")] = None,
                 returnUrl: Annotated[str, _desc("Redirect URL after payment completion.")] = None) -> str:
    """Retrieve billing statements. Returns invoice amounts, dates, and payment URLs."""
    try:
        log('info', 'Tool called: get_invoices')
        params = {k: v for k, v in {**get_auth(), 'fromDate': fromDate, 'toDate': toDate, 'page': page, 'returnUrl': returnUrl}.items() if v is not None}
        data = _checked(_session.get(f"{BASE_URL}/Invoices", params=params, timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('get_invoices', data))
    except Exception as e:
        raise ToolError(_format_error('get_invoices', e)) from e

@mcp.tool(annotations=CREATES_ORDER, structured_output=False)
def add_color_library(imagesPath: Annotated[list[str], _desc("Local file paths or public URLs of colour swatch images.")]) -> str:
    """Register colour reference images (swatches) for use with colour matching. Returns colorwayIds that can be passed to upload_image. Accepts local image files (uploaded automatically) or public URLs."""
    try:
        log('info', 'Tool called: add_color_library', {'count': len(imagesPath)})
        if not imagesPath:
            raise ValueError("imagesPath must contain at least one image path or URL")
        resolved_urls = [ensure_url(p) for p in imagesPath]
        payload = {**get_auth(), 'imagesUrl': resolved_urls}
        data = _checked(_session.post(f"{BASE_URL}/AddColorLibrary", json=payload, timeout=REQUEST_TIMEOUT))
        check_api_error(data)
        return tool_result_text(data, platform_next_step('add_color_library', data))
    except Exception as e:
        raise ToolError(_format_error('add_color_library', e)) from e

if __name__ == "__main__":
    mcp.run()
