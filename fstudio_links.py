"""Read-only source relationships. Never execute code or return arbitrary config values."""
from collections import Counter, defaultdict
from pathlib import Path
import json
import re

REFS = {'Window': 'screen', 'WindowId': 'screen', 'KeyWindowId': 'screen',
        'StartWindowId': 'screen', 'NumberKeyBoardId': 'screen', 'CharKeyBoardId': 'screen',
        'MacroId': 'macro', 'MacroUniqueId': 'macro', 'AddressLabelId': 'label',
        'TagName': 'tag', 'DeviceId': 'device'}
EMPTY_ID = '00000000-0000-0000-0000-000000000000'
FIELDS = set(REFS) | {'MainAddress', 'RegisterId', 'Abbreviation', 'SubAddress',
                      'DeviceAlias', 'PLCName', 'AddressType', 'DataType', 'WordCount'}
SENSITIVE = re.compile('password|passwd|secret|token|credential|privatekey|permission|userlevel|email', re.I)
SCOPE = ('Source references only. Macro calls report literal offsets, not computed addresses. '
         'No C preprocessing, indirect addressing, execution or runtime state.')


def indexed_nodes(node, prefix=''):
    """Walk XML in document order with one-based indices among same-name siblings."""
    counts = {}
    for child in node:
        name = child.tag.split('}')[-1]
        counts[name] = counts.get(name, 0) + 1
        path = f'{prefix}/{name}[{counts[name]}]'
        yield path, child
        yield from indexed_nodes(child, path)


def configs(m, p, kind):
    directory = p / ('HMI/System' if kind == 'system' else 'HMI/Macro')
    for file in sorted(directory.rglob('*.cfg')):
        rel = file.relative_to(p)
        if any(x.lower() in ('backups', 'temp', 'bin') for x in rel.parts):
            continue
        if not m.allowed(file).is_relative_to(p):
            raise ValueError('Config outside project')
        yield {'kind': kind, 'file': str(rel)}, m.xml(file)


def candidates(root):
    yield '/', root
    yield from indexed_nodes(root)


def system_fields(m, p):
    for source, root in configs(m, p, 'system'):
        yield {**source, 'path': '/', 'section': root.tag.split('}')[-1]}
        for path, node in indexed_nodes(root):
            if SENSITIVE.search(path) or len(node):
                continue
            field = node.tag.split('}')[-1]
            row = {**source, 'path': path}
            named_item = field == 'Name' and Path(source['file']).stem in {
                'AlertAndEventConfigInfo', 'DataSampleConfigInfo', 'PlanTaskConfigInfo'}
            if node.tag == m.Q(field) and (field in FIELDS or named_item) and node.text:
                row['value'] = node.text[:256]
            yield row


def binding(m, node, path):
    return dict(address=m.text(node, 'MainAddress').strip(),
                register=m.text(node, 'RegisterId').strip(),
                device=m.text(node, 'DeviceId').strip(),
                abbreviation=m.text(node, 'Abbreviation'),
                source_element=node.tag.split('}')[-1], property_path=path)


# Blank comments and strings while preserving line numbers and columns.
IGNORED = re.compile(r"""//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""", re.S)
CALL = re.compile(r'\b((?:Get|Set)(?:DWord|Word|Bit|Float))\s*\(\s*@([\w]+)@\s*,\s*'
                  r'(0|[1-9][0-9]*)\s*(?=[,)])')


def macro_aliases(m, root):
    aliases = defaultdict(list)
    for path, item in indexed_nodes(root):
        if item.tag != m.Q('MacroAddressInfo'):
            continue
        kind = m.text(item, 'AddressType')
        if kind not in ('Word', 'Bit'):
            continue
        nodes = item.findall(m.Q(kind + 'Address'))
        if len(nodes) == 1:
            aliases[m.text(item, 'Name')].append(binding(m, nodes[0], path + '/' + kind + 'Address[1]'))
    return aliases


def calls(m, root):
    aliases = macro_aliases(m, root)
    code = IGNORED.sub(lambda x: re.sub(r'[^\n]', ' ', x[0]), m.text(root, 'SourceCode'))
    for match in CALL.finditer(code):
        func, alias, offset = match.groups()
        target = aliases.get(alias, [])
        info = target[0].copy() if len(target) == 1 else dict(register='', device='')
        base = info.pop('address', '')
        yield dict(**info, address=offset, base_address=base, alias=alias, function=func,
                   line=code.count('\n', 0, match.start()) + 1,
                   column=match.start() - code.rfind('\n', 0, match.start()),
                   evidence='literal_offset', alias_resolved=len(target) == 1)


def sources(m, p, kind, screen):
    if kind in ('all', 'controls'):
        for s in m.screens(p):
            if screen is not None and screen not in (s['name'], s['id'], s['file']):
                continue
            root = m.xml(p / s['file'])
            src = dict(kind='screen', screen=s['name'], id=s['id'], file=s['file'])
            yield src, root
    if kind in ('all', 'macros'):
        for src, root in configs(m, p, 'macros'):
            yield dict(src, kind='macro', name=m.text(root, 'Name'), id=m.text(root, 'UniqueId')), root
    if kind in ('all', 'system'):
        yield from configs(m, p, 'system')


def edges(m, p, kind='all', screen=None):
    for src, root in sources(m, p, kind, screen):
        controls = {}
        window_functions = {a.find(m.Q('Window')): m.text(a, 'FuncType') for a in root.iter()
                               if m.text(a, 'FuncType') in ('Close', 'ControlBar')}
        if src['kind'] == 'screen':
            gs = root.find(m.Q('Graphicses'))
            if gs is not None:
                for path, g in indexed_nodes(gs):
                    if path.count('/') == 1:
                        controls[path] = m.text(g, 'UniqueId')
        for path, node in candidates(root):
            owner = src
            if controls and path.startswith('/Graphicses[1]/'):
                key = '/' + path.split('/', 3)[2]
                owner = dict(src, control_id=controls.get(key, ''))
            if src['kind'] == 'system' and SENSITIVE.search(path):
                continue
            if node.find(m.Q('MainAddress')) is not None:
                info = binding(m, node, path)
                if info['address'] and info['register']:
                    yield owner, 'address', dict(info, evidence='xml',
                                                 word_count=m.text(node, 'WordCount'),
                                                 sub_address=m.text(node, 'SubAddress'))
            field = node.tag.split('}')[-1]
            value = (node.text or '').strip()
            if field in REFS and node.tag == m.Q(field) and value and value != EMPTY_ID:
                target = dict(id=value, property_path=path)
                if node in window_functions:
                    target['function'] = window_functions[node]
                yield owner, REFS[field], target
        if src['kind'] == 'macro':
            for info in calls(m, root):
                yield src, 'address', info


def project_map(m, p, args):
    relation = args.get('relation', 'all')
    if relation not in {'all', 'address', *REFS.values()}:
        raise ValueError('Unknown relation')
    names = defaultdict(list)
    for s in m.screens(p):
        names['screen', s['id']].append(s['name'])
    for src, _ in sources(m, p, 'macros', None):
        names['macro', src['id']].append(src['name'])
    query = args.get('query', '').strip().casefold()
    start, limit = args.get('offset', 0), args.get('limit', 50)
    counts, rows, total = Counter(), [], 0
    for source, rel, target in edges(m, p):
        if relation not in ('all', rel):
            continue
        if rel in ('screen', 'macro'):
            choices = names[rel, target['id']]
            target['resolved'] = len(choices) == 1
            if target['resolved']:
                target['name'] = choices[0]
        row = dict(source=source, relation=rel, target=target)
        if query and query not in json.dumps(row, ensure_ascii=False).casefold():
            continue
        if start <= total < start + limit:
            rows.append(row)
        counts[rel] += 1
        total += 1
    return dict(total=total, counts=dict(counts), offset=start, edges=rows, scope=SCOPE)
