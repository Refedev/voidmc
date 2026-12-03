"""Export the built-in game rule registry and 26.1 editor wire fixtures."""
import argparse
import json
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportGameRules.java'
    jar = run_probe(minecraft, java, reference, exporter)
    source = reference / 'native-gamerules.json'
    native = json.loads(source.read_bytes())
    javap = java.with_name('javap' + java.suffix)

    def disassemble(cls):
        return subprocess.check_output([str(javap), '-p', '-c', '-cp', str(jar), cls], text=True)

    code = disassemble('net.minecraft.network.protocol.game.GameProtocols')
    fields = re.findall(r'// Field net/minecraft/network/protocol/\w+/\w+PacketTypes\.'
                        r'((?:CLIENTBOUND|SERVERBOUND)_\w+):Lnet/minecraft/network/protocol/PacketType;', code)
    packets = {}
    for name in ('CLIENTBOUND_GAME_RULE_VALUES', 'SERVERBOUND_SET_GAME_RULE', 'SERVERBOUND_CLIENT_COMMAND',
                 'CLIENTBOUND_ENTITY_EVENT'):
        direction = name.split('_', 1)[0]
        packets[name] = [entry for entry in fields if entry.startswith(direction)].index(name)
    assert tuple(packets.values()) == (0x27, 0x39, 0x0c, 0x22)
    assert (native['request'], native['request_hex'], len(native['rules'])) == (2, '02', 59)
    assert sum(row['default_enabled'] for row in native['rules']) == 58
    assert native['values_hex'] == native['update_hex']

    client_player = disassemble('net.minecraft.client.player.LocalPlayer')
    handles = client_player.split('public void handleEntityEvent(byte);', 1)[1]
    assert re.search(r'^\s*24:\s+36\s*$', handles, re.MULTILINE)
    assert re.search(r'^\s*37: getstatic.+PermissionSet\.NO_PERMISSIONS:', handles, re.MULTILINE)
    assert re.search(r'^\s*26:\s+56\s*$', handles, re.MULTILINE)
    assert re.search(r'^\s*57: getstatic.+LevelBasedPermissionSet\.GAMEMASTER:', handles, re.MULTILINE)
    menu = disassemble('net.minecraft.client.gui.screens.options.OptionsScreen')
    assert 'Permissions.COMMANDS_GAMEMASTER:' in menu
    screen = disassemble('net.minecraft.client.gui.screens.options.InWorldGameRulesScreen')
    assert 'REQUEST_GAMERULE_VALUES:' in screen and 'serverProvidedRules:' in screen
    listener = disassemble('net.minecraft.server.network.ServerGamePacketListenerImpl')
    for start in ('public void handleSetGameRule(', 'private void sendGameRuleValues()'):
        assert 'Permissions.COMMANDS_GAMEMASTER:' in listener.split(start, 1)[1][:2900]
    damage_groups = (
        ('is_drowning', 'drowning_damage'), ('is_fall', 'fall_damage'),
        ('is_fire', 'fire_damage'), ('is_freezing', 'freeze_damage'),
    )
    damage_rules = {}
    player = disassemble('net.minecraft.world.entity.player.Player')
    with ZipFile(jar) as archive:
        def tag_values(name):
            path = f'data/minecraft/tags/damage_type/{name}.json'
            for item in json.loads(archive.read(path))['values']:
                value = item if isinstance(item, str) else item['id']
                if value.startswith('#minecraft:'):
                    yield from tag_values(value.removeprefix('#minecraft:'))
                else:
                    yield value

        for tag, rule in damage_groups:
            assert re.search(rf'DamageTypeTags\.{tag.upper()}:.*?GameRules\.{rule.upper()}:', player, re.S)
            for key in tag_values(tag):
                assert key.startswith('minecraft:') and key not in damage_rules
                damage_rules[key] = rule

    rows = [[row['name'].removeprefix('minecraft:'), row['default'], row.get('range'), row['default_enabled']]
            for row in native['rules']]
    permissions = (24, 26)
    metadata = dict(minecraft='26.1', protocol=775, jar_sha256=JAR_SHA256, native_sha256=digest(source),
                    exporter_sha256=digest(exporter), packets=packets, request=native['request'],
                    permissions=permissions, damage_rules=damage_rules, rules=rows)
    (project / 'mcserver/data/game_rules.json').write_text(
        json.dumps(metadata, separators=(',', ':')) + '\n', encoding='utf-8',
    )
    fixture = {name: value for name, value in native.items() if name != 'rules'}
    fixture.update(packets=packets, native_sha256=metadata['native_sha256'], permissions=permissions)
    (project / 'tests/data/gamerules_native.json').write_text(
        json.dumps(fixture, separators=(',', ':')) + '\n', encoding='utf-8',
    )
    print('Verified 59 rule definitions, four packet IDs, native parsing and player damage tags.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    options = parser.parse_args()
    build(options.minecraft.resolve(), options.java.resolve(), options.reference.resolve(), options.project.resolve())
