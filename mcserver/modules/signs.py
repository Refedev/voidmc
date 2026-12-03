"""Optional signs with bounded, per-chunk text and event-driven edit ownership."""
import asyncio
from dataclasses import dataclass, field, replace
from functools import lru_cache
import json
from pathlib import Path

from ..events import (BlockInteractEvent, PacketReceiveEvent, PlayerDeathEvent,
                      PlayerLeaveEvent, PlayerPositionEvent, PlayerWorldResetEvent)
from ..interaction_data import interaction_data
from ..protocol.packets.gameplay import LevelEvent
from ..protocol.packets.signs import BlockEntityData, OpenSignEditor, UpdateSign, valid_line
from ..statistics import award_stat
from ..world.sign_placement import is_front_text, is_hanging_sign, is_sign, should_chain
from ..world.signs import EMPTY_SIGN, EMPTY_SIGN_TAG, Sign, strip_sign_formatting
from .block_interaction import broadcast_block_sound


@lru_cache(maxsize=1)
def _native_signs():
    data = json.loads((Path(__file__).parents[1] / 'data/signs.json').read_bytes())
    items = {identity: action for action, identity in data['applicators'].items()}
    sounds = {name: (identifier, 4, 1., 1., 16.) for name, identifier in data['sounds'].items()}
    return items, sounds, data['types'], data['wax_event']


@dataclass(slots=True)
class _Column:
    records: dict = field(default_factory=dict)
    size: int = 0


@dataclass(frozen=True, slots=True)
class _Editor:
    player: object
    world: object
    position: tuple
    block: object


class _PlacedSign:
    __slots__ = ('module', 'player', 'position', 'block', 'editor')

    def __init__(self, module, player, position, block):
        self.module, self.player, self.position, self.block = module, player, position, block
        self.editor = None

    def valid(self):
        return True

    def commit(self):
        self.editor = self.module._claim(self.player, self.position, self.block)

    def abort(self):
        pass

    async def publish(self):
        if self.editor is not None:
            await self.module._open(self.editor, True)


class SignsModule:
    """Keep text for changed signs. Untouched signs share one immutable default."""

    def __init__(self, inventory=None, *, max_signs=4096, max_bytes=4 * 1024 * 1024,
                 max_chunk_signs=256, max_chunk_bytes=128 * 1024, max_editors=256):
        for name, value, upper in (
            ('max_signs', max_signs, 65536), ('max_bytes', max_bytes, 64 * 1024 * 1024),
            ('max_chunk_signs', max_chunk_signs, 512), ('max_chunk_bytes', max_chunk_bytes, 512 * 1024),
            ('max_editors', max_editors, 4096),
        ):
            if type(value) is not int or not 1 <= value <= upper:
                raise ValueError(f'{name} must be in 1..{upper}')
            setattr(self, name, value)
        self.inventory = inventory
        self._columns = {}
        self._editors = {}
        self._locks = {}
        self.sign_count = self.tag_bytes = 0
        self.server = None

    def setup(self, context):
        server = context.server
        if self.server is not None or hasattr(server, '_signs'):
            raise ValueError('install one signs module per server')
        if self.inventory is not None:
            parent = self.inventory._context
            if parent is None or parent._closed or parent.server is not server:
                raise ValueError('install the inventory provider first')
            context.add_cleanup(parent.add_async_cleanup(context.aclose))
        self.blocks = interaction_data()
        self.items, self.sounds, self.types, self.wax_event = _native_signs()
        self.server = server
        server._signs = self
        context.add_cleanup(self._clear)
        context.add_cleanup(server.provide_block_entities(self))
        context.add_cleanup(server.observe_block_commits(self._on_blocks))
        context.add_cleanup(server.observe_instance_removals(lambda world: self._on_blocks(world, None, None)))
        if self.inventory is not None:
            context.on(BlockInteractEvent, self._on_placement, priority=85)
            context.on(PacketReceiveEvent, self._on_packet, priority=100)
            context.on(PlayerPositionEvent, self._on_position)
            for event in (PlayerDeathEvent, PlayerLeaveEvent, PlayerWorldResetEvent):
                context.on(event, self._on_player_reset, priority=-50)

    def _clear(self):
        del self.server._signs
        self.server = None
        self._columns.clear()
        self._editors.clear()
        self._locks.clear()
        self.sign_count = self.tag_bytes = 0

    @staticmethod
    def _key(world, position):
        return world, position[0] // 16, position[2] // 16

    def _known_world(self, world):
        return self.server is not None and world is not None and self.server.instances.get(world.name) is world

    def _block_at(self, world, position):
        x, y, z = position
        if (self._known_world(world) and all(type(v) is int for v in position)
                and abs(x) < 30_000_000 and abs(z) < 30_000_000
                and world.encoder.min_y <= y < world.encoder.min_y + world.encoder.height):
            block = self.blocks.block(world.get_block(*position))
            if is_sign(block):
                return block
        return None

    def is_sign_state(self, state):
        return state is not None and is_sign(self.blocks.block(state))

    def needs_block_entity_refresh(self, world, position, previous):
        block = self._block_at(world, position)
        if block is None:
            return False
        if self._entry(world, position, block) is not None:
            return True
        if previous is not None and self.is_sign_state(state := previous.get(position)):
            return self.blocks.block(state) is not block
        return False

    def _entry(self, world, position, block):
        key = self._key(world, position)
        column = self._columns.get(key)
        if column is not None:
            entry = column.records.get(position)
            if entry is not None:
                if entry[0] is block:
                    return entry
                self._remove(key, column, position)
        return None

    def get(self, world, position):
        """Return an immutable sign, including blank signs, or None at other blocks."""
        position = tuple(position)
        block = self._block_at(world, position)
        if block is None:
            return None
        entry = self._entry(world, position, block)
        return entry[1] if entry is not None else EMPTY_SIGN

    def _remove(self, key, column, position):
        _, _, tag = column.records.pop(position)
        column.size -= len(tag)
        self.tag_bytes -= len(tag)
        self.sign_count -= 1
        if not column.records:
            self._columns.pop(key)

    def _store(self, world, position, block, sign):
        key = self._key(world, position)
        column = self._columns.get(key)
        old = column.records.get(position) if column is not None else None
        if sign == (old[1] if old is not None else EMPTY_SIGN):
            return False
        if sign == EMPTY_SIGN:
            self._remove(key, column, position)
            return True
        tag = sign.encode()
        added = int(old is None)
        size = len(tag) - (len(old[2]) if old is not None else 0)
        if (self.sign_count + added > self.max_signs or self.tag_bytes + size > self.max_bytes
                or (len(column.records) if column is not None else 0) + added > self.max_chunk_signs
                or (column.size if column is not None else 0) + size > self.max_chunk_bytes):
            raise MemoryError('sign storage limit reached')
        if column is None:
            column = self._columns[key] = _Column()
        column.records[position] = block, sign, tag
        column.size += size
        self.tag_bytes += size
        self.sign_count += added
        return True

    async def set_text(self, world, position, lines, *, front=True):
        """Update four plain lines for an application and publish the current sign."""
        if type(front) is not bool or not isinstance(lines, (list, tuple)) or len(lines) != 4:
            raise ValueError('sign text requires one boolean side and four lines')
        if not all(valid_line(line) for line in lines):
            raise ValueError('invalid sign line')
        position = tuple(position)
        block = self._block_at(world, position)
        if block is None:
            raise ValueError('position is not a sign in an active instance')
        entry = self._entry(world, position, block)
        sign = entry[1] if entry is not None else EMPTY_SIGN
        result = sign.with_text(front, replace(sign.text(front), lines=tuple(lines)))
        if not self._store(world, position, block, result):
            return False
        self._release(self._locks.get((world, position)))
        await world.publish_block_entity(position)
        return True

    def _packet(self, position, block, tag):
        kind = 'hanging_sign' if is_hanging_sign(block) else 'sign'
        return BlockEntityData(position, self.types[kind], tag)

    def chunk_block_entities(self, world, cx, cz):
        column = self._columns.get((world, cx, cz))
        if column is None:
            return ()
        return (self._packet(position, block, tag) for position, (block, _, tag) in column.records.items()
                if self._block_at(world, position) is block)

    def block_entity_at(self, world, position):
        block = self._block_at(world, position)
        entry = self._entry(world, position, block)
        if entry is not None:
            return self._packet(position, entry[0], entry[2])
        return self._packet(position, block, EMPTY_SIGN_TAG) if block is not None else None

    def _on_blocks(self, world, changes, reset):
        if changes is None:
            for key in tuple(self._columns):
                if key[0] is world and (reset is None or key[1:] == reset):
                    column = self._columns.pop(key)
                    self.sign_count -= len(column.records)
                    self.tag_bytes -= column.size
            for editor in tuple(self._editors.values()):
                if editor.world is world and (reset is None or self._key(world, editor.position)[1:] == reset):
                    self._release(editor)
            return
        if not (self._columns or self._locks):
            return
        for x, y, z, state in changes:
            position = x, y, z
            key = self._key(world, position)
            column = self._columns.get(key)
            entry = column.records.get(position) if column is not None else None
            editor = self._locks.get((world, position))
            if entry is not None or editor is not None:
                block = self.blocks.block(state)
                if entry is not None and entry[0] is not block:
                    self._remove(key, column, position)
                if editor is not None and editor.block is not block:
                    self._release(editor)

    def _can_act(self, player, world, position):
        return (self._known_world(world) and self.inventory is not None and player.instance is world
                and player.game_mode in (0, 1) and self.inventory._active_in(player, world)
                and self.inventory.menu_token(player) is None and self.inventory.in_view(player, position))

    def _in_editor_range(self, editor):
        player, position = editor.player, editor.position
        px, py, pz = player.position
        height = 1.27 if self.inventory.inventories[player].sneaking else 1.62
        eye = px, py + height, pz
        distance = sum(max(lo - axis, axis - (lo + 1), 0.) ** 2 for axis, lo in zip(eye, position))
        reach = 9. if player.game_mode == 1 else 8.5
        return distance < reach * reach

    def _valid_editor(self, editor):
        return (self._editors.get(editor.player) is editor
                and self._can_act(editor.player, editor.world, editor.position)
                and self._in_editor_range(editor)
                and self._block_at(editor.world, editor.position) is editor.block)

    def _release(self, editor):
        if editor is not None and self._editors.get(editor.player) is editor:
            del self._editors[editor.player]
            self._locks.pop((editor.world, editor.position), None)

    def _editor_at(self, world, position):
        editor = self._locks.get((world, position))
        if editor is not None and not self._valid_editor(editor):
            self._release(editor)
            return None
        return editor

    def _claim(self, player, position, block):
        world = player.instance
        if not self._can_act(player, world, position) or self._block_at(world, position) is not block:
            return None
        owner = self._editor_at(world, position)
        if owner is not None and owner.player is not player:
            return None
        sign = self.get(world, position)
        if sign.waxed or (owner is None and player not in self._editors and len(self._editors) >= self.max_editors):
            return None
        self._release(self._editors.get(player))
        editor = _Editor(player, world, position, block)
        self._editors[player] = self._locks[world, position] = editor
        return editor

    async def _open(self, editor, front):
        def current():
            if self._valid_editor(editor):
                return OpenSignEditor(editor.position, front)
            self._release(editor)
            return None

        try:
            await editor.player.connection._send_current(current)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            self._release(editor)
            await editor.player.connection.close()

    def _on_placement(self, event):
        if event.cancelled or event.action != 'place':
            return
        for pos, old, state in event.changes:
            if pos == event.position:
                block = self.blocks.block(state)
                if is_sign(block) and self.blocks.block(old) is not block:
                    event.add_effect(_PlacedSign(self, event.player, pos, block))
                return

    def _on_position(self, event):
        editor = self._editors.get(event.player)
        if editor is not None and not self._valid_editor(editor):
            self._release(editor)

    def _on_player_reset(self, event):
        self._release(self._editors.get(event.player))

    async def _on_packet(self, event):
        packet, connection = event.packet, event.connection
        if event.cancelled or not isinstance(packet, UpdateSign) or not connection.play_joined:
            return
        event.cancelled = True
        player = connection.play.player
        editor = self._editors.get(player)
        if editor is None or editor.position != packet.position:
            return
        try:
            if not self._valid_editor(editor):
                return
            sign = self.get(editor.world, editor.position)
            if sign.waxed:
                return
            lines = tuple(strip_sign_formatting(line) for line in packet.lines)
            updated = sign.with_text(packet.front, replace(sign.text(packet.front), lines=lines))
            try:
                changed = self._store(editor.world, editor.position, editor.block, updated)
            except MemoryError:
                changed = True  # Repair the client's optimistic edit with the stored tag.
        finally:
            self._release(editor)
        if changed:
            await editor.world.publish_block_entity(editor.position)

    async def use(self, player, inventory, packet, item, slot, held_state):
        """Use one side of a sign after the shared interaction reach checks."""
        world, position = player.instance, packet.location
        if (not self._can_act(player, world, position)
                or inventory.sneaking and (inventory.held is not None or inventory.slots[45] is not None)):
            return False
        state = world.get_block(*position)
        block = self.blocks.block(state)
        if not is_sign(block):
            return False
        held_block = self.blocks.block(held_state) if held_state is not None else None
        if should_chain(block, state, packet.face, held_block):
            return False
        sign = self.get(world, position)
        editor = self._editor_at(world, position)
        if editor is not None and editor.player is not player:
            return True
        if sign.waxed and packet.hand == 0:
            await broadcast_block_sound(world, position, self.sounds['hanging_failed' if is_hanging_sign(block) else 'failed'])
            return True
        if sign.waxed:
            return False
        front = is_front_text(block, state, position, player.position)
        action = self.items.get(item.item_id) if item is not None else None
        face = sign.text(front)
        if action == 'honeycomb':
            updated, effect = replace(sign, waxed=True), None
        elif action is not None and any(face.lines):
            if action in ('ink_sac', 'glow_ink_sac'):
                effect = 'glow' if action == 'glow_ink_sac' else 'ink'
                face = replace(face, glowing=effect == 'glow')
            else:
                effect = 'dye'
                face = replace(face, color=action)
            updated = sign.with_text(front, face)
        else:
            updated, effect = sign, None
        if updated != sign:
            return await self._apply_style(player, world, position, state, block, sign, updated,
                                           inventory, item, slot, effect)
        if packet.hand != 0:
            return False
        editor = self._claim(player, position, block)
        if editor is not None:
            await self._open(editor, front)
        return True

    async def _apply_style(self, player, world, position, state, block, original, updated, inventory, item, slot, effect):
        prior = self._editor_at(world, position)
        lease = prior if prior is not None else self._claim(player, position, block)
        if lease is None:
            return True
        mode, effects = player.game_mode, ()
        event = BlockInteractEvent(player, position, 'interact', ())
        try:
            try:
                await self.server.events.emit(event)
            finally:
                effects = event.effects
            if (event.cancelled or event.player is not player or event.position != position
                    or event.action != 'interact' or event.changes != ()
                    or not self._valid_editor(lease) or player.game_mode != mode
                    or not self.inventory.reachable(player, position)
                    or inventory is not self.inventory.inventories.get(player) or inventory.slots[slot] is not item
                    or slot not in (45, 36 + inventory.selected)
                    or world.get_block(*position) != state
                    or self.get(world, position) is not original
                    or any(not entry.valid() for entry in effects)):
                return True
            try:
                self._store(world, position, block, updated)
            except MemoryError:
                return True
            if updated.waxed:
                self._release(lease)
            if mode == 0:
                inventory.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                inventory.bump()
            for entry in effects:
                entry.commit()
            award_stat(player, 'used', item.item_id)
            try:
                await world.publish_block_entity(position)
                if effect is None:
                    await self._publish_wax(world, position)
                else:
                    await broadcast_block_sound(world, position, self.sounds[effect])
            finally:
                try:
                    if mode == 0:
                        await self.inventory.refresh_inventory(player)
                finally:
                    for entry in effects:
                        await entry.publish()
            return True
        finally:
            if prior is None:
                self._release(lease)
            for entry in reversed(effects):
                entry.abort()

    async def _publish_wax(self, world, position):
        packet = LevelEvent(self.wax_event, position, 0)
        cx, cz = position[0] // 16, position[2] // 16
        for player in tuple(world.players):
            connection = player.connection
            if not player.has_chunk(cx, cz) or connection.closing:
                continue
            try:
                async with asyncio.timeout(.25):
                    await connection.send(packet)
            except (ConnectionError, OSError, asyncio.TimeoutError):
                await connection.close()
