"""Check untyped module boundaries against real preset objects, without running gameplay."""
import ast
import asyncio
import importlib
import inspect
import unittest
from collections import defaultdict
from pathlib import Path

from mcserver import Server, ServerConfig, VanillaPreset, modules
from mcserver.modules.persistence import PersistenceModule

_MISSING = object()


def service_reference(server, node):
    """Resolve literal server.service(...) and getattr(world.server, ...) lookups."""
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        return service_reference(server, node.values[-1])
    if not isinstance(node, ast.Call):
        return None
    if (isinstance(node.func, ast.Attribute) and node.func.attr in ('service', 'require_service')
            and node.args and isinstance(node.args[0], ast.Constant)):
        return server.service(node.args[0].value)
    if isinstance(node.func, ast.Name) and node.func.id == 'getattr' and len(node.args) >= 2:
        target, name = node.args[:2]
        if isinstance(target, ast.Attribute) and target.attr == 'server' and isinstance(name, ast.Constant):
            return vars(server).get(name.value)
    return None


def check_call(call, function):
    # Starred arguments have no fixed arity. Never evaluate source expressions.
    if any(isinstance(arg, ast.Starred) for arg in call.args) or any(not k.arg for k in call.keywords):
        return
    try:
        signature = inspect.signature(function)
    except (ValueError, TypeError):
        return
    signature.bind(*call.args, **{k.arg: k.value for k in call.keywords})


def check_event(node, types):
    # A shared callback may narrow its event with isinstance inside the body.
    params = [a.arg for a in node.args.args if a.arg not in ('self', 'cls')]
    if not params:
        return
    for ref in ast.walk(node):
        if (isinstance(ref, ast.Attribute) and isinstance(ref.value, ast.Name)
                and ref.value.id == params[0] and not any(hasattr(t, ref.attr) for t in types)):
            yield ref.lineno, f'{ast.unparse(ref)} missing on ' + ', '.join(t.__name__ for t in types)


def check_method(server, owner, method):
    aliases = {'self': owner}
    nodes = [n for n in ast.walk(method) if isinstance(n, (ast.Assign, ast.Call, ast.Attribute))]
    # ast.walk is breadth first. A later assignment in an else branch must
    # not change the inferred service at an earlier call.
    for node in sorted(nodes, key=lambda n: (n.lineno, n.col_offset)):
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                aliases[node.targets[0].id] = service_reference(server, node.value)
            continue
        ref = node.func if isinstance(node, ast.Call) else node
        if not isinstance(ref, ast.Attribute) or not isinstance(ref.ctx, ast.Load):
            continue
        source = ref.value
        if isinstance(source, ast.Name):
            target = aliases.get(source.id)
        elif isinstance(source, ast.Attribute) and isinstance(source.value, ast.Name) and source.value.id == 'self':
            target = getattr(owner, '__dict__', {}).get(source.attr)
        else:
            target = service_reference(server, source)
        if target is None or not type(target).__module__.startswith('mcserver.'):
            continue
        if inspect.getattr_static(target, ref.attr, _MISSING) is _MISSING:
            if target is not owner or isinstance(node, ast.Call):
                yield ref.lineno, f'{ast.unparse(ref)} missing on {type(target).__name__}'
        elif isinstance(node, ast.Call):
            try:
                check_call(node, getattr(target, ref.attr))
            except TypeError as exc:
                yield node.lineno, f'{ast.unparse(ref)} {exc}'


def check_module(server, module, tree, events, owners):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            types = events.get((module.__name__, node.lineno))
            if types:
                yield from check_event(node, types)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            # Includes packet constructors and imported module helpers.
            fn = vars(module).get(node.func.id)
            if (inspect.isclass(fn) or inspect.isfunction(fn)) and fn.__module__.startswith('mcserver.'):
                try:
                    check_call(node, fn)
                except TypeError as exc:
                    yield node.lineno, f'{node.func.id} {exc}'
        elif isinstance(node, ast.ClassDef):
            owner = owners.get(vars(module).get(node.name))
            if owner is not None:
                for method in node.body:
                    if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        yield from check_method(server, owner, method)


class ModuleContracts(unittest.TestCase):
    def test_event_fields_and_module_calls(self):
        server = Server(ServerConfig(worker_cores=1))
        self.addCleanup(lambda: asyncio.run(server.shutdown()))
        VanillaPreset.creative(seed=42, structures=True, nether=True, end=True,
                               weather='clear', border_diameter=500).install(server, create_demo_zombie=True)
        server.install(PersistenceModule('.', load_on_setup=False, save_on_shutdown=False))
        owners = {type(obj): obj for obj in server.services.values()}
        events = defaultdict(set)
        for event_type, listeners in server.events._listeners.items():
            for _, _, callback in listeners:
                inspect.signature(callback).bind(event_type)
                if inspect.ismethod(callback):
                    owners[type(callback.__self__)] = callback.__self__
                if hasattr(callback, '__code__'):
                    code = callback.__code__
                    events[callback.__module__, code.co_firstlineno].add(event_type)
        for obj in tuple(owners.values()):
            for value in getattr(obj, '__dict__', {}).values():
                if type(value).__module__.startswith('mcserver.modules.'):
                    owners[type(value)] = value

        errors = set()
        root = Path(modules.__file__).parent
        for path in sorted(root.rglob('*.py')):
            source = path.parent if path.stem == '__init__' else path.with_suffix('')
            module = importlib.import_module('.'.join(source.relative_to(root.parent.parent).parts))
            tree = ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
            for line, message in check_module(server, module, tree, events, owners):
                errors.add(f'{path.name}:{line} {message}')
        if errors:
            self.fail('\n'.join(sorted(errors)))
