import { describe, it, expect, beforeAll } from 'vitest';
import { execFile } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

/**
 * Successful results are compact JSON with an optional next_step; errors may carry a
 * "Next step:" recovery line. Both are built by the shared helpers, once per language, and
 * the two implementations must emit byte-identical text.
 */
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const common = require('../../../shared/node/pixelz-common.js');
const DUMP = path.resolve(__dirname, '../../python/dump_result_texts.py');

const PLATFORM_VARS = 'PIXELZ_PLATFORM_EMAIL and PIXELZ_PLATFORM_API_KEY';
const AUTOMATION_VARS = 'PIXELZ_AUTOMATION_CLIENT_ID and PIXELZ_AUTOMATION_CLIENT_SECRET';

const job = (status_name: string, job_type = 'RemoveBackground') =>
    ({ job_type, status: { status_code: 0, status_name }, result: { result_image_url: 'https://x.test/r.png', result_trimap_vector_url: null } });
const image = (StatusId: number, FinalImagesURL: string[] = []) =>
    ({ ErrorCode: 'NoError', Message: '', ImageStatus: { ImageTicket: 'abc', StatusId, StatusName: 'n', FinalImagesURL, IsPaid: false } });

const CASES: any[] = [
    { kind: 'automation', data: { job_id: 'j1' } },
    ...['Created', 'ReadyForProcess', 'Processing', 'Completed', 'Delivered', 'Failed', 'Unknown'].map(s => ({ kind: 'automation', data: job(s) })),
    { kind: 'automation', data: job('Completed', 'CreateTrimap') },
    { kind: 'automation', data: { keys: [{ kid: 'k', pem: 'p' }] } },
    { kind: 'automation', data: ['not', 'an', 'object'] },
    { kind: 'automation', data: null },
    { kind: 'automation', data: { text: 'ünïcödé — ok', n: 1.5 } },
    ...['upload_image', 'white_glove_service', 'stack_image'].map(tool => ({ kind: 'platform', tool, data: { ErrorCode: 'NoError', Message: '', ImageTicket: 'abc', IsTrial: 'false' } })),
    { kind: 'platform', tool: 'upload_image', data: { ErrorCode: 'NoError', Message: '' } },
    ...[0, 10, 12, 20, 60, 66, 70, 72, 78, 80, 90, 95, 100, 999].map(code => ({ kind: 'platform', tool: 'get_image_status', data: image(code) })),
    { kind: 'platform', tool: 'get_image_status', data: image(100, ['/final/a.jpg']) },
    { kind: 'platform', tool: 'get_image_status', data: { ErrorCode: 'NoError', Message: '', ImageStatus: { StatusId: '95' } } },
    { kind: 'platform', tool: 'list_images', data: { ErrorCode: 'NoError', Message: '', Images: Array(10).fill({ ImageTicket: 't' }) } },
    { kind: 'platform', tool: 'list_images', data: { ErrorCode: 'NoError', Message: '', Images: Array(9).fill({ ImageTicket: 't' }) } },
    { kind: 'platform', tool: 'list_images', args: { page: 3, imagesPerPage: 2 }, data: { ErrorCode: 'NoError', Message: '', Images: [{}, {}] } },
    { kind: 'platform', tool: 'list_images', data: { ErrorCode: 'NoError', Message: '', Images: [] } },
    { kind: 'platform', tool: 'delete_image', data: { ErrorCode: 'NoError', Message: 'Image was deleted' } },
    { kind: 'platform', tool: 'count_images', data: { ErrorCode: 0, Message: null, Count: 4 } },
    ...['[AUTH_ERROR] Missing x', '[HTTP_401] {}', '[HTTP_403] {}', '[HTTP_404] {"error":"nf"}', '[HTTP_429] slow', '[HTTP_500] boom', '[HTTP_503] x',
        '[HTTP_400] bad', '[TIMEOUT] Request timed out after 90 seconds', '[NETWORK_ERROR] ECONNREFUSED', '[VALIDATION_ERROR] jobId: required',
        '[API_ERROR] Foo: bar', '[UPLOAD_UNAVAILABLE] HTTP 403: use a URL', 'Unknown tool']
        .map(message => ({ kind: 'error', message, credentialVars: PLATFORM_VARS })),
    { kind: 'error', message: '[TIMEOUT] Request timed out after 90 seconds', credentialVars: AUTOMATION_VARS, sync: true },
    { kind: 'error', message: '[HTTP_401] {"error":"invalid_client"}', credentialVars: AUTOMATION_VARS },
];

function runNode(c: any): string {
    if (c.kind === 'automation') return common.toolResultText(c.data, common.automationNextStep(c.data));
    if (c.kind === 'platform') return common.toolResultText(c.data, common.platformNextStep(c.tool, c.data, c.args));
    return common.withRecoveryHint(c.message, { sync: c.sync ?? false, credentialVars: c.credentialVars });
}

let python: string[];

beforeAll(async () => {
    python = await new Promise<string[]>((resolve, reject) => {
        const child = execFile('python', [DUMP], { timeout: 60_000, encoding: 'buffer' }, (err, out, stderr) =>
            (err ? reject(new Error(`${err.message}\n${stderr}`)) : resolve(JSON.parse(out.toString('utf8')))));
        child.stdin!.end(Buffer.from(JSON.stringify(CASES), 'utf8'));
    });
}, 90_000);

describe('tool result texts', () => {
    it('Node and Python produce byte-identical texts for every case', () => {
        expect(python).toEqual(CASES.map(runNode));
    });

    it('results are compact JSON without the no-error envelope', () => {
        const text = common.toolResultText({ ErrorCode: 'NoError', Message: '', Count: 4 });
        expect(text).toBe('{"Count":4}');
        // A meaningful Message, and any real error code, stay.
        expect(common.toolResultText({ ErrorCode: 'NoError', Message: 'Image was deleted' })).toBe('{"Message":"Image was deleted"}');
    });

    it('next_step follows the outcome', () => {
        const parse = (c: any) => JSON.parse(runNode(c)).next_step;
        expect(parse({ kind: 'automation', data: { job_id: 'j' } })).toMatch(/^Job queued.*never call it in a loop/);
        expect(parse({ kind: 'automation', data: job('Processing') })).toMatch(/^Still processing/);
        expect(parse({ kind: 'automation', data: job('Completed', 'CreateTrimap') })).toContain('pass that URL as trimapUrl');
        expect(parse({ kind: 'automation', data: job('Completed') })).not.toContain('trimapUrl');
        expect(parse({ kind: 'automation', data: job('Failed') })).toContain('ask before resubmitting');
        expect(parse({ kind: 'platform', tool: 'get_image_status', data: image(95) })).toContain('waiting for a reply from the user');
        expect(parse({ kind: 'platform', tool: 'get_image_status', data: image(80) })).toMatch(/^Finished/);
        expect(parse({ kind: 'platform', tool: 'get_image_status', data: image(60) })).toMatch(/^In production/);
        expect(parse({ kind: 'platform', tool: 'get_image_status', data: image(100) })).toBeUndefined();
        expect(parse({ kind: 'platform', tool: 'upload_image', data: { ImageTicket: 'abc' } })).toMatch(/^Order created/);
        expect(parse({ kind: 'platform', tool: 'list_images', args: { page: 3, imagesPerPage: 2 }, data: { Images: [{}, {}] } })).toContain('page=4');
        expect(parse({ kind: 'platform', tool: 'list_images', data: { Images: [{}] } })).toBeUndefined();
    });

    it('credential hints point at .env and never invite pasting a key', () => {
        for (const message of ['[AUTH_ERROR] Missing x', '[HTTP_401] {}', '[HTTP_403] {}']) {
            const out = common.withRecoveryHint(message, { credentialVars: PLATFORM_VARS });
            expect(out).toContain(`check ${PLATFORM_VARS} in the Pixelz .env file`);
            expect(out).toContain('Never ask the user to paste a key into the chat.');
        }
    });

    it('messages that already say what to do get no extra line', () => {
        for (const message of ['[VALIDATION_ERROR] x: y', '[UPLOAD_UNAVAILABLE] use a URL', '[HTTP_400] bad', 'Unknown tool']) {
            expect(common.withRecoveryHint(message, { credentialVars: PLATFORM_VARS })).toBe(message);
        }
    });

    it('checkApiError reports rejected Platform credentials as an auth error', () => {
        expect(() => common.checkApiError({ ErrorCode: 'InvalidCustomerInformation', Message: 'bad key' }))
            .toThrow('[AUTH_ERROR] Platform API rejected the credentials: bad key');
        expect(() => common.checkApiError({ ErrorCode: 'Other', Message: 'm' })).toThrow('[API_ERROR] Other: m');
    });
});
