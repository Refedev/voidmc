/* Capture piston pushability, structure results and play packets from Java 26.1. */
import com.google.gson.Gson;
import io.netty.buffer.Unpooled;
import java.io.ByteArrayOutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;
import java.util.function.Predicate;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.Packet;
import net.minecraft.network.protocol.game.*;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.world.damagesource.DamageSource;
import net.minecraft.world.entity.*;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.entity.BlockEntityType;
import net.minecraft.world.level.block.piston.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.border.WorldBorder;
import net.minecraft.world.level.material.PushReaction;
import net.minecraft.world.level.storage.ValueInput;
import net.minecraft.world.level.storage.ValueOutput;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

public final class ExportPistons {
    private static final BlockPos BASE = new BlockPos(0, 64, 0);
    private static final Direction EAST = Direction.EAST;

    private static final class ProbeLevel extends ServerLevel {
        Map<BlockPos, BlockState> cells;
        WorldBorder border;
        ProbeEntity actor;

        ProbeLevel() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public BlockState getBlockState(BlockPos pos) {
            return cells.getOrDefault(pos, Blocks.AIR.defaultBlockState());
        }
        @Override public int getMinY() { return -64; }
        @Override public int getMaxY() { return 319; }
        @Override public WorldBorder getWorldBorder() { return border; }
        @Override public List<Entity> getEntities(Entity except, AABB box, Predicate<? super Entity> filter) {
            return actor != null && actor != except && actor.getBoundingBox().intersects(box) && filter.test(actor)
                ? List.of(actor) : List.of();
        }
    }

    private static final class ProbeEntity extends Entity {
        Vec3 velocity;
        boolean grounded, supported;
        ProbeEntity(ProbeLevel world) { super(EntityType.PIG, world); }

        @Override public boolean onGround() { return grounded; }
        @Override public boolean isSupportedBy(BlockPos pos) { return supported; }
        @Override public Vec3 getDeltaMovement() { return velocity; }
        @Override public void setDeltaMovement(double x, double y, double z) { velocity = new Vec3(x,y,z); }
        @Override public void move(MoverType type, Vec3 delta) {
            if (type != MoverType.PISTON) throw new AssertionError(type);
            point(position().add(delta));
            setBoundingBox(getBoundingBox().move(delta));
        }
        @Override public void applyEffectsFromBlocks(Vec3 from, Vec3 to) {}
        @Override public void removeLatestMovementRecording() {}
        @Override protected void defineSynchedData(SynchedEntityData.Builder builder) {}
        @Override protected void readAdditionalSaveData(ValueInput input) {}
        @Override protected void addAdditionalSaveData(ValueOutput output) {}
        @Override public boolean hurtServer(ServerLevel level, DamageSource source, float amount) { return false; }

        void point(Vec3 value) {
            try {
                var field = Entity.class.getDeclaredField("position");
                field.setAccessible(true);
                field.set(this, value);
            } catch (ReflectiveOperationException e) {
                throw new AssertionError(e);
            }
        }
    }

    private static List<Double> vector(Vec3 vector) {
        return List.of(vector.x, vector.y, vector.z);
    }

    private static List<Double> bounds(AABB box) {
        return List.of(box.minX, box.minY, box.minZ, box.maxX, box.maxY, box.maxZ);
    }

    private static Map<String,Object> motion(ProbeLevel world, sun.misc.Unsafe unsafe,
            BlockState moved, Direction facing, boolean extend, boolean source, Vec3 point,
            boolean grounded, boolean supported) throws Exception {
        world.actor = (ProbeEntity)unsafe.allocateInstance(ProbeEntity.class);
        world.actor.grounded = grounded;
        world.actor.supported = supported;
        world.actor.velocity = new Vec3(.2, .3, -.1);
        world.actor.point(point);
        world.actor.setBoundingBox(new AABB(point.x-.3,point.y,point.z-.3,point.x+.3,point.y+1.8,point.z+.3));
        var marker = Blocks.MOVING_PISTON.defaultBlockState().setValue(BlockStateProperties.FACING, facing);
        var tile = new PistonMovingBlockEntity(BASE, marker, moved, facing, extend, source);
        var push = PistonMovingBlockEntity.class.getDeclaredMethod("moveCollidedEntities",
            net.minecraft.world.level.Level.class, BlockPos.class, float.class, PistonMovingBlockEntity.class);
        var carry = PistonMovingBlockEntity.class.getDeclaredMethod("moveStuckEntities",
            net.minecraft.world.level.Level.class, BlockPos.class, float.class, PistonMovingBlockEntity.class);
        push.setAccessible(true);
        carry.setAccessible(true);
        var progress = PistonMovingBlockEntity.class.getDeclaredField("progress");
        progress.setAccessible(true);
        var out = new LinkedHashMap<String,Object>();
        out.put("state", Block.getId(moved));
        out.put("facing", facing.get3DDataValue());
        out.put("extend", extend);
        out.put("source", source);
        out.put("position", vector(point));
        out.put("grounded", grounded);
        out.put("supported", supported);
        var samples = new ArrayList<>();
        for (int step = 0; step < 3; step++) {
            progress.setFloat(tile, step * .5f);
            var shape = tile.getCollisionShape(world, BASE).toAabbs().stream().map(ExportPistons::bounds).toList();
            if (step < 2) {
                push.invoke(null, world, BASE, (step + 1) * .5f, tile);
                carry.invoke(null, world, BASE, (step + 1) * .5f, tile);
            }
            samples.add(List.of(vector(world.actor.position()), vector(world.actor.velocity), shape));
        }
        out.put("samples", samples);
        return out;
    }

    private static List<Integer> pos(BlockPos p) {
        return List.of(p.getX(), p.getY(), p.getZ());
    }

    private static Object structure(ProbeLevel world, boolean extend) {
        var input = new ArrayList<List<Integer>>();
        world.cells.forEach((p, s) -> input.add(List.of(p.getX(), p.getY(), p.getZ(), Block.getId(s))));
        var resolver = new PistonStructureResolver(world, BASE, EAST, extend);
        boolean ok = resolver.resolve();
        return List.of(extend, input, ok,
            ok ? resolver.getToPush().stream().map(ExportPistons::pos).toList() : List.of(),
            ok ? resolver.getToDestroy().stream().map(ExportPistons::pos).toList() : List.of());
    }

    private static String payload(Packet<? super ClientGamePacketListener> packet, RegistryAccess registry) {
        var codec = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(), registry);
        try {
            codec.encode(buffer, packet);
            return io.netty.buffer.ByteBufUtil.hexDump(buffer);
        } finally {
            buffer.release();
        }
    }

    private static byte[] pack(byte[] reactions) {
        var directories = new ByteArrayOutputStream();
        var pages = new LinkedHashMap<String, Integer>();
        var pool = new ByteArrayOutputStream();
        for (int at = 0; at < reactions.length; at += 32) {
            byte[] page = new byte[16];
            for (int i = 0; i < 32 && at + i < reactions.length; i++) {
                page[i / 2] |= (byte)(reactions[at + i] << ((i & 1) * 4));
            }
            String key = Base64.getEncoder().encodeToString(page);
            var index = pages.get(key);
            if (index == null) {
                index = pages.size();
                if (index >= 256) throw new IllegalStateException("piston pages need wider indexes");
                pages.put(key, index);
                pool.writeBytes(page);
            }
            directories.write(index);
        }
        directories.writeBytes(pool.toByteArray());
        return directories.toByteArray();
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        Path output = Path.of(args[0]);
        var unsafe = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        unsafe.setAccessible(true);
        var allocator = (sun.misc.Unsafe)unsafe.get(null);
        var world = (ProbeLevel)allocator.allocateInstance(ProbeLevel.class);
        world.border = new WorldBorder();
        world.cells = new LinkedHashMap<>();
        byte[] reactions = new byte[Block.BLOCK_STATE_REGISTRY.size()];
        for (int id = 0; id < reactions.length; id++) {
            BlockState state = Block.stateById(id);
            if (state.isAir()) reactions[id] = 0;
            else if (PistonBaseBlock.isPushable(state, world, BASE, EAST, false, EAST)) {
                reactions[id] = (byte)(PistonBaseBlock.isPushable(state, world, BASE, EAST, false, EAST.getOpposite())
                    ? 1 : 3);
            } else if (state.getPistonPushReaction() == PushReaction.DESTROY) reactions[id] = 2;
            else reactions[id] = 4;
        }
        Files.write(output.resolve("piston_reactions.bin"), pack(reactions));

        var fixtures = new ArrayList<>();
        for (int count : new int[]{0, 1, 12, 13}) {
            world.cells.clear();
            for (int x = 1; x <= count; x++) world.cells.put(BASE.east(x), Blocks.STONE.defaultBlockState());
            fixtures.add(structure(world, true));
        }
        for (Block material : List.of(Blocks.OBSIDIAN, Blocks.CHEST, Blocks.DANDELION,
                Blocks.BLUE_GLAZED_TERRACOTTA, Blocks.WATER, Blocks.SLIME_BLOCK, Blocks.HONEY_BLOCK)) {
            world.cells.clear();
            world.cells.put(BASE.east(), material.defaultBlockState());
            fixtures.add(structure(world, true));
            world.cells.clear();
            world.cells.put(BASE.east(2), material.defaultBlockState());
            fixtures.add(structure(world, false));
        }
        var materials = List.of(Blocks.AIR, Blocks.AIR, Blocks.AIR, Blocks.STONE, Blocks.SLIME_BLOCK,
            Blocks.HONEY_BLOCK, Blocks.BEDROCK, Blocks.KELP, Blocks.BLUE_GLAZED_TERRACOTTA, Blocks.WATER);
        var random = new Random(775);
        for (int i = 0; i < 160; i++) {
            boolean extend = (i & 1) == 0;
            world.cells.clear();
            for (int x = 1; x <= 4; x++) {
                for (int y = 0; y < 2; y++) {
                    for (int z = -1; z <= 1; z++) {
                        if (!extend && x == 1 && y == 0 && z == 0) continue;
                        var material = materials.get(random.nextInt(materials.size()));
                        if (material != Blocks.AIR) world.cells.put(BASE.offset(x,y,z), material.defaultBlockState());
                    }
                }
            }
            fixtures.add(structure(world, extend));
        }
        var registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var moving = Blocks.MOVING_PISTON.defaultBlockState().setValue(BlockStateProperties.FACING, EAST);
        var head = Blocks.PISTON_HEAD.defaultBlockState().setValue(BlockStateProperties.FACING, EAST);
        var tile = new PistonMovingBlockEntity(BASE.east(), moving, head, EAST, true, true);
        var packets = new ArrayList<String>();
        var actions = List.of(PistonBaseBlock.TRIGGER_EXTEND, PistonBaseBlock.TRIGGER_CONTRACT,
            PistonBaseBlock.TRIGGER_DROP);
        for (int action : actions) {
            packets.add(payload(new ClientboundBlockEventPacket(BASE, Blocks.PISTON, action, EAST.get3DDataValue()),
                registry));
        }
        var packetConstructor = ClientboundBlockEntityDataPacket.class.getDeclaredConstructor(
            BlockPos.class, BlockEntityType.class, CompoundTag.class);
        packetConstructor.setAccessible(true);
        packets.add(payload(packetConstructor.newInstance(BASE.east(), BlockEntityType.PISTON,
            tile.getUpdateTag(registry)), registry));
        var metadata = new LinkedHashMap<String,Object>();
        var ticks = PistonMovingBlockEntity.class.getDeclaredField("TICKS_TO_EXTEND");
        ticks.setAccessible(true);
        var offset = PistonMovingBlockEntity.class.getDeclaredField("PUSH_OFFSET");
        offset.setAccessible(true);
        metadata.put("minecraft", "26.1");
        metadata.put("protocol", 775);
        metadata.put("max_push", PistonStructureResolver.MAX_PUSH_DEPTH);
        metadata.put("motion_ticks", ticks.getInt(null));
        metadata.put("push_offset", offset.getDouble(null));
        metadata.put("push_limit", PistonMovingBlockEntity.TICK_MOVEMENT);
        metadata.put("actions", actions);
        metadata.put("tile_type", BuiltInRegistries.BLOCK_ENTITY_TYPE.getId(BlockEntityType.PISTON));
        metadata.put("state_count", reactions.length);
        metadata.put("native_sha256", HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(reactions)));
        Files.writeString(output.resolve("pistons.json"), new Gson().toJson(metadata) + "\n");
        var result = new LinkedHashMap<String,Object>();
        result.put("packets", packets);
        result.put("structures", fixtures);
        Files.writeString(output.resolve("pistons-native.json"), new Gson().toJson(result) + "\n");

        var motion = new LinkedHashMap<String,Object>();
        motion.put("limit", PistonMovingBlockEntity.TICK_MOVEMENT);
        var player = ClientboundPlayerPositionPacket.of(37,
            new PositionMoveRotation(new Vec3(1.51,64.,.5), Vec3.ZERO, 32f, -7f),
            Set.of(Relative.DELTA_X, Relative.DELTA_Y, Relative.DELTA_Z));
        motion.put("player", payload(player, registry));
        var runs = new ArrayList<>();
        for (Direction direction : Direction.values()) {
            var point = new Vec3(.5 + direction.getStepX() * .4, 64.1 + direction.getStepY() * .55,
                .5 + direction.getStepZ() * .4);
            runs.add(motion(world, allocator, Blocks.STONE.defaultBlockState(), direction, true, false, point, false, false));
            var shaft = Blocks.PISTON_HEAD.defaultBlockState().setValue(BlockStateProperties.FACING, direction);
            runs.add(motion(world, allocator, shaft, direction, true, true, point, false, false));
            var piston = Blocks.PISTON.defaultBlockState().setValue(BlockStateProperties.FACING, direction);
            runs.add(motion(world, allocator, piston, direction, false, true, point, false, false));
        }
        for (boolean supported : List.of(true,false)) {
            runs.add(motion(world, allocator, Blocks.HONEY_BLOCK.defaultBlockState(), EAST, true, false,
                new Vec3(-.2,64.9375,.5), true, supported));
        }
        runs.add(motion(world, allocator, Blocks.SLIME_BLOCK.defaultBlockState(), EAST, true, false,
            new Vec3(.35,64.1,.5), false, false));
        runs.add(motion(world, allocator, Blocks.SLIME_BLOCK.defaultBlockState(), Direction.WEST, true, false,
            new Vec3(.65,64.1,.5), false, false));
        motion.put("runs", runs);
        Files.writeString(output.resolve("piston-motion-native.json"), new Gson().toJson(motion) + "\n");
    }
}
