"""Verify credentials and tool calling without printing secrets or memory content."""
import json
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError


def config():
    values = {}
    for line in (Path(__file__).resolve().parents[1] / '.env').read_text().splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def post(url, token, payload):
    request = Request(url, data=json.dumps(payload).encode(), headers={
        'Authorization': token, 'Content-Type': 'application/json'}, method='POST')
    with urlopen(request, timeout=45) as response:
        return json.load(response)


def check_nebius(values):
    # Deliberately fixed endpoint: credentials are never sent to an arbitrary URL.
    endpoint = 'https://api.tokenfactory.nebius.com/v1/chat/completions'
    authorization = 'Bearer ' + values['NEBIUS_API_KEY']
    messages = [{'role': 'user', 'content': 'Use add_numbers to add 2 and 3. Then answer with only the result.'}]
    definition = {'type': 'function', 'function': {
        'name': 'add_numbers', 'description': 'Add two integers.',
        'parameters': {'type': 'object', 'properties': {
            'a': {'type': 'integer'}, 'b': {'type': 'integer'}},
            'required': ['a', 'b'], 'additionalProperties': False}}}
    result = post(endpoint, authorization, {'model': values['NEBIUS_MODEL'],
        'messages': messages, 'tools': [definition], 'max_tokens': 1024,
        'tool_choice': {'type': 'function', 'function': {'name': 'add_numbers'}}})
    message = result['choices'][0]['message']
    calls = message.get('tool_calls', [])
    if len(calls) != 1 or calls[0]['function']['name'] != 'add_numbers':
        return {'status': 'failed', 'reason': 'Expected tool request not returned'}
    call = calls[0]
    arguments = json.loads(call['function']['arguments'])
    if set(arguments) != {'a', 'b'} or any(type(x) is not int for x in arguments.values()):
        return {'status': 'failed', 'reason': 'Invalid tool arguments'}
    if sorted(arguments.values()) != [2, 3]:
        return {'status': 'failed', 'reason': 'Unexpected tool arguments'}
    messages.extend([{'role': 'assistant', 'content': message.get('content'), 'tool_calls': calls},
        {'role': 'tool', 'tool_call_id': call['id'], 'content': str(arguments['a'] + arguments['b'])}])
    final = post(endpoint, authorization, {'model': values['NEBIUS_MODEL'],
        'messages': messages, 'max_tokens': 1024})
    answer = (final['choices'][0]['message'].get('content') or '').strip()
    return {'status': 'passed' if answer == '5' else 'partial',
        'tool_request': 'passed', 'argument_validation': 'passed',
        'local_execution': 'passed', 'final_answer': 'passed' if answer == '5' else 'unexpected format'}


def check_mem0(values):
    result = post('https://api.mem0.ai/v3/memories/search/', 'Token ' + values['MEM0_API_KEY'], {
        'query': 'SprintPulse connection verification',
        'filters': {'user_id': 'sprintpulse-connection-check'}, 'top_k': 1})
    if not isinstance(result, (dict, list)):
        return {'status': 'failed', 'reason': 'Unexpected response type'}
    return {'status': 'passed', 'operation': 'scoped search', 'memory_writes': 0}


def main():
    values = config()
    results = {}
    for name, action, required in [('nebius', check_nebius, ['NEBIUS_API_KEY', 'NEBIUS_MODEL']),
                                    ('mem0', check_mem0, ['MEM0_API_KEY'])]:
        if any(not values.get(k) for k in required):
            results[name] = {'status': 'failed', 'reason': 'Missing configuration'}
            continue
        try:
            results[name] = action(values)
        except HTTPError as error:
            results[name] = {'status': 'failed', 'http_status': error.code}
        except (URLError, TimeoutError):
            results[name] = {'status': 'failed', 'reason': 'Network or timeout error'}
        except Exception as error:
            results[name] = {'status': 'failed', 'error_type': type(error).__name__}
    print(json.dumps(results, indent=2))
    return 0 if all(r['status'] == 'passed' for r in results.values()) else 1

if __name__ == '__main__':
    raise SystemExit(main())
