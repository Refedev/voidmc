"""Build compact fishing parameters and native fixtures from an installed 26.1 JAR."""
import argparse
import hashlib
from itertools import groupby
import json
from pathlib import Path
import sys
from zipfile import ZipFile

from build_passive_spawning import digest, run_probe


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportFishing.java'
    jar = run_probe(minecraft, java, reference, exporter)
    source = reference / 'native-fishing.json'
    native = json.loads(source.read_bytes())
    assert (len(native['open_cases']), len(native['enchant_cases'])) == (64, 144)
    sys.path.insert(0, str(project))
    from mcserver.enchantments import STORED_ENCHANTMENTS_COMPONENT, landing_data
    from mcserver.game_data import game_data
    from mcserver.potions import potion_id

    assert native['stored_component'] == STORED_ENCHANTMENTS_COMPONENT
    item_id = game_data().item_id
    enchant_ids = {name.removeprefix('minecraft:'): i for i, name in enumerate(landing_data()['enchantment_registry'])}
    enchants = {}
    for name, (enchantability, lower, levels) in native['enchants'].items():
        candidates = []
        for rows, group in groupby(levels):
            lower += sum(1 for _ in group)
            candidates.append([lower, [[enchant_ids[key], level, weight] for key, level, weight in rows]])
        enchants[item_id(name)] = [enchantability, candidates]
    conflicts = {enchant_ids[key]: sum(1 << enchant_ids[name] for name in values)
                 for key, values in native['incompatible'].items()}

    resources = {}
    with ZipFile(jar) as archive:
        def read_json(path):
            content = archive.read('data/minecraft/' + path + '.json')
            resources[path] = hashlib.sha256(content).hexdigest()
            return json.loads(content)

        def table_entries(path):
            pools = read_json(path)['pools']
            assert len(pools) == 1 and pools[0]['rolls'] == 1.0 and pools[0]['bonus_rolls'] == 0.0
            return pools[0]['entries']

        loot = []
        jungle = ()
        for row in table_entries('loot_table/gameplay/fishing'):
            assert row['type'] == 'minecraft:loot_table'
            path = row['value'].removeprefix('minecraft:')
            treasure = path.endswith('/treasure')
            conditions = [{'condition': 'minecraft:entity_properties', 'entity': 'this',
                           'predicate': {'type_specific': {'type': 'minecraft:fishing_hook', 'in_open_water': True}}}]
            assert row.get('conditions', []) == (conditions if treasure else [])
            entries = []
            for entry in table_entries('loot_table/' + path):
                assert entry['type'] == 'minecraft:item'
                name = entry['name']
                count, damage, potion, enchant = 1, 0, None, False
                for function in entry.get('functions', []):
                    match function['function']:
                        case 'minecraft:set_count':
                            assert not function['add'] and function['count'] == int(function['count'])
                            count = int(function['count'])
                        case 'minecraft:set_damage':
                            distribution = function['damage']
                            assert not function['add'] and distribution['type'] == 'minecraft:uniform' and distribution['min'] == 0
                            damage = distribution['max']
                        case 'minecraft:set_potion':
                            potion = potion_id(function['id'])
                        case 'minecraft:enchant_with_levels':
                            assert function['levels'] == 30.0 and function['options'] == '#minecraft:on_random_loot'
                            enchant = True
                        case _:
                            raise ValueError('unsupported fishing loot function')
                only_jungle = bool(entry.get('conditions'))
                if only_jungle:
                    (condition,) = entry['conditions']
                    assert condition['condition'] == 'minecraft:location_check' and name == 'minecraft:bamboo'
                    jungle = condition['predicate']['biomes']
                entries.append([item_id(name), entry.get('weight', 1), count, damage, potion, enchant, only_jungle])
            loot.append([row.get('weight', 1), row.get('quality', 0), treasure, entries])

        bonuses = []
        for name, effect in (('lure', 'fishing_time_reduction'), ('luck_of_the_sea', 'fishing_luck_bonus')):
            levels = read_json('enchantment/' + name)
            (entry,) = levels['effects']['minecraft:' + effect]
            assert set(entry) == {'effect'}
            effect = entry['effect']
            assert effect['type'] == 'minecraft:add' and effect['value']['type'] == 'minecraft:linear'
            assert effect['value']['base'] == effect['value']['per_level_above_first']
            bonuses.append([enchant_ids[name], levels['max_level'], effect['value']['base']])

    runtime = {key: native[key] for key in ('entity', 'metadata', 'sound_category', 'particles', 'reel_event')}
    packed = (reference / 'open_water.bin').read_bytes()
    assert len(packed) == (len(game_data().flags)+3)//4
    runtime.update(minecraft='26.1', protocol=775, jar_sha256=digest(jar), exporter_sha256=digest(exporter),
                   native_sha256=digest(source), open_water_sha256=hashlib.sha256(packed).hexdigest(),
                   resources=resources, fishing_rod=item_id('fishing_rod'), enchanted_book=item_id('enchanted_book'),
                   loot=loot, enchants=enchants, conflicts=conflicts, jungle=jungle, bonuses=bonuses)
    (project / 'mcserver/data/fishing_open_water.bin').write_bytes(packed)
    (project / 'mcserver/data/fishing.json').write_text(json.dumps(runtime, separators=(',', ':'))+'\n', encoding='utf-8')
    fixture = {key: native[key] for key in ('open_cases', 'enchant_cases', 'metadata_hex', 'stored_component')}
    fixture['native_sha256'] = runtime['native_sha256']
    (project / 'tests/data/fishing_native.json').write_text(json.dumps(fixture, separators=(',', ':'))+'\n', encoding='utf-8')
    print('Verified native fishing metadata, 64 open-water cases and 144 treasure enchantment cases')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('minecraft', type=Path)
    parser.add_argument('java', type=Path)
    parser.add_argument('reference', type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    options = parser.parse_args()
    build(options.minecraft.resolve(), options.java.resolve(), options.reference.resolve(), options.project.resolve())
