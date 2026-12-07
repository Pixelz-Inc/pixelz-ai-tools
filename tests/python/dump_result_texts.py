"""Run the Python result-shaping helpers over cases read as JSON from stdin, for the Node parity test.

tests/node/platform/toolResults.test.ts feeds the same cases to the Node helpers and requires
byte-identical output, so the next_step and recovery texts cannot drift between the tracks.
"""
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../shared/python')))

import pixelz_common  # noqa: E402


def run(case):
    kind = case['kind']
    if kind == 'automation':
        data = case['data']
        return pixelz_common.tool_result_text(data, pixelz_common.automation_next_step(data))
    if kind == 'platform':
        data = case['data']
        return pixelz_common.tool_result_text(data, pixelz_common.platform_next_step(case['tool'], data, case.get('args')))
    if kind == 'error':
        return pixelz_common.with_recovery_hint(case['message'], case['credentialVars'], case.get('sync', False))
    raise ValueError(kind)


if __name__ == '__main__':
    # utf-8 both ways: Windows defaults to a legacy code page for pipes.
    cases = json.loads(sys.stdin.buffer.read().decode('utf-8'))
    sys.stdout.buffer.write(json.dumps([run(c) for c in cases], ensure_ascii=False).encode('utf-8'))
