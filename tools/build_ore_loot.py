"""Extract the ordinary player-mined ore loot branches from the 26.1 client."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

JAR = 'bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'


def build(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != JAR:
        raise ValueError('Expected the Minecraft Java 26.1 release')
    tables = {}
    with ZipFile(path) as archive:
        prefix = 'data/minecraft/loot_table/blocks/'
        for file in sorted(archive.namelist()):
            if not file.startswith(prefix) or not file.endswith('_ore.json'):
                continue
            name = Path(file).stem
            pool, = json.loads(archive.read(file))['pools']
            choice, = pool['entries']
            silk, ordinary = choice['children']
            enchant, = silk['conditions'][0]['predicate']['predicates']['minecraft:enchantments']
            assert enchant == {'enchantments':'minecraft:silk_touch','levels':{'min':1}}
            assert silk['name'] == 'minecraft:' + name
            low = high = 1
            formula = None
            for function in ordinary['functions']:
                kind = function['function']
                if kind == 'minecraft:set_count':
                    count = function['count']
                    assert count['type'] == 'minecraft:uniform' and not function.get('add')
                    low, high = int(count['min']), int(count['max'])
                elif kind == 'minecraft:apply_bonus':
                    assert function['enchantment'] == 'minecraft:fortune'
                    formula = function['formula'].removeprefix('minecraft:')
                    assert formula in ('ore_drops', 'uniform_bonus_count')
                    if formula == 'uniform_bonus_count':
                        assert function['parameters']['bonusMultiplier'] == 1
                else:
                    assert kind == 'minecraft:explosion_decay'
            assert formula
            tables[name] = [ordinary['name'].removeprefix('minecraft:'), low, high, formula]
    dest = Path(__file__).resolve().parents[1] / 'mcserver/data/ore_loot.json'
    dest.write_text(json.dumps(tables, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('jar', type=Path)
    build(parser.parse_args().jar)
