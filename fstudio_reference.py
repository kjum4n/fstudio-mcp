"""Vendor reference catalogues and a fixed loopback editor client.

Never starts applications, obtains tokens, calls cloud endpoints or contacts PLCs.
"""
from pathlib import Path
import hashlib
import http.client
import json
import re
import xml.etree.ElementTree as ET

SEARCH = {
    'tags': '/api/VariableTags/Search',
    'aliases': '/api/AddressLabel/Search',
    'registers': '/api/SystemRegister/Search',
    'functions': '/api/BuiltInFunc/Search',
    'devices': '/api/plcDevice/Search',
}


def source(root, relative):
    if root is None:
        raise ValueError('native-root not configured')
    path = (Path(root) / relative).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError('Vendor reference escapes native-root')
    data = path.read_bytes()
    if len(data) > 4 * 1024 * 1024 or b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ValueError('Unsupported vendor reference XML')
    return ET.fromstring(data), {'file': str(path), 'sha256': hashlib.sha256(data).hexdigest()}


def localized(element, tag, language):
    if language not in ('en', 'zh'):
        raise ValueError('language must be en or zh')
    choices = element.findall(tag)
    return next((x for x in choices if x.get('Lang') == language),
                next((x for x in choices if x.get('Lang') == 'en'), choices[0] if choices else None))


def words(element):
    return ''.join(element.itertext()).strip() if element is not None else ''


def registers(root, query='', language='en', offset=0, limit=20):
    document, provenance = source(root, 'Device/HMI/SysRegs.CFG')
    rows = []
    exact = re.fullmatch(r'(SRWR|SRBR|SRW|SRB|LW|LB|RW)\s*(\d+)', query.strip(), re.I)
    for group in document.findall('Group'):
        group_text = localized(group, 'Language', language)
        for item in group.findall('Register'):
            selected = localized(item, 'Language', language)
            english = localized(item, 'Language', 'en')
            name = selected.get('Name', '') if selected is not None else ''
            english_name = english.get('Name', '') if english is not None else ''
            match = re.search(r'(SRWR|SRBR|SRW|SRB|LW|LB|RW)\s*(\d+)', english_name, re.I)
            start = int(item.get('MainAddress', '0'))
            count = int(item.get('RegCount', '1'))
            prefix = match.group(1).upper() if match else None
            row = {'name': name, 'description': words(selected), 'prefix': prefix,
                   'register_id': item.get('RegId'), 'address_width': item.get('AddressWidth'),
                   'start': start, 'count': count, 'end': start + count - 1,
                   'group': group_text.get('Name', '') if group_text is not None else ''}
            if exact:
                if prefix != exact.group(1).upper() or not start <= int(exact.group(2)) <= row['end']:
                    continue
            elif query.casefold() not in json.dumps(row, ensure_ascii=False).casefold():
                continue
            rows.append(row)
    return {'total': len(rows), 'offset': offset, 'registers': rows[offset:offset + limit],
            'source': provenance, 'scope': 'Installed vendor reference; availability depends on HMI model and firmware. No device read/write.'}


def macro_api(root, query='', language='en', offset=0, limit=10):
    document, provenance = source(root, 'Macro/Config/InputHelper.cfg')
    rows = []
    def visit(node, group=''):
        name = words(localized(node, 'Name', language))
        function = node.findtext('Function')
        if function:
            paras = localized(node, 'Paras', language)
            rows.append({'function': function.strip(), 'name': name, 'group': group,
                         'help': words(localized(node, 'Tip', language)),
                         'code': words(localized(node, 'Code', language)),
                         'example': words(localized(node, 'Example', language)),
                         'parameters': [dict(x.attrib) for x in paras.findall('Para')] if paras is not None else [],
                         'return': dict(paras.find('Ret').attrib) if paras is not None and paras.find('Ret') is not None else None})
        for child in node.findall('Node'):
            visit(child, name or group)
    for node in document.findall('Node'):
        visit(node)
    exact = [row for row in rows if row['function'].casefold() == query.strip().casefold()]
    rows = exact or [row for row in rows if query.casefold() in json.dumps(row, ensure_ascii=False).casefold()]
    return {'total': len(rows), 'offset': offset, 'functions': rows[offset:offset + limit],
            'source': provenance, 'scope': 'Vendor macro editor input help, not a complete C standard library reference; no macro execution.'}


def installation(root):
    if root is None:
        raise ValueError('native-root not configured')
    root = Path(root).resolve()
    paths = {'editor': 'Bin/FStudio.exe', 'dto': 'Bin/Flexem.Studio.Dtos.dll',
             'compiler': 'Macro/Compiler/armeabi-4.8.3/bin/arm-none-linux-gnueabi-gcc-4.8.3.exe',
             'register_catalogue': 'Device/HMI/SysRegs.CFG', 'macro_catalogue': 'Macro/Config/InputHelper.cfg',
             'vendor_mcp': 'Macro/McpServer/McpServer.exe',
             'ai_editor_package': 'Macro/AICodeEditor/CodeEditor/CodeEditor'}
    return {'native_root': str(root), 'components': {name: {'path': str(root / relative), 'present': (root / relative).is_file()} for name, relative in paths.items()},
            'starts_processes': False, 'scope': 'Filesystem inspection only; present files do not prove runtime compatibility.'}


def request(method, endpoint, payload=None):
    if (method, endpoint) not in {('GET', '/api/GetProjectPath')} | {('POST', p) for p in SEARCH.values()}:
        raise ValueError('Endpoint is outside the reviewed allowlist')
    connection = http.client.HTTPConnection('127.0.0.1', 8273, timeout=3)
    try:
        body = None if payload is None else json.dumps(payload).encode('utf-8')
        connection.request(method, endpoint, body, {'Content-Type': 'application/json'})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError('Editor HTTP status: ' + str(response.status))
        data = response.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            raise ValueError('Editor response exceeds size limit')
        return json.loads(data.decode('utf-8-sig')) if data.strip() else []
    finally:
        connection.close()


def editor_status():
    try:
        value = request('GET', '/api/GetProjectPath')
        if not isinstance(value, dict) or value.get('success') is not True or not isinstance(value.get('data'), str):
            raise ValueError('Editor did not report a current project')
        return {'available': True, 'active_hmi_directory': value['data'], 'endpoint': 'http://127.0.0.1:8273'}
    except (OSError, ValueError, http.client.HTTPException) as error:
        return {'available': False, 'error': str(error), 'endpoint': 'http://127.0.0.1:8273',
                'action': 'Start the native AI macro editor with a work-copy project; this tool does not start it or log in.'}


def editor_search(project, kind, query):
    if kind not in SEARCH or not query.strip() or len(query) > 500:
        raise ValueError('Invalid search kind or query')
    status = editor_status()
    if not status['available']:
        raise ValueError('Native editor bridge unavailable: ' + status['error'])
    if Path(status['active_hmi_directory']).resolve() != Path(project).resolve() / 'HMI':
        raise ValueError('Open editor project differs from requested work copy')
    result = request('POST', SEARCH[kind], {'Query': query})
    if isinstance(result, dict) and (result.get('success') is False or result.get('error')):
        raise ValueError('Editor search reported failure')
    if not isinstance(result, list):
        raise ValueError('Unexpected editor search response; not treating text errors as success')
    return {'results': result, 'scope': 'Native editor index; index freshness and live compatibility require verification.'}
