/* Capture redstone torch signals, support and burnout from the Java 26.1 runtime. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.io.ByteArrayOutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.HexFormat;
import java.util.List;
import java.util.LinkedHashMap;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.game.ClientboundLevelEventPacket;
import net.minecraft.network.protocol.game.GameProtocols;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.util.RandomSource;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.redstone.Orientation;
import net.minecraft.world.ticks.LevelTicks;

public final class ExportRedstoneTorches {
    private static final BlockPos TORCH = new BlockPos(3, 64, -2);

    private static final class ProbeLevel extends ServerLevel {
        long time;
        boolean power;
        BlockState state;
        BlockPos support;
        LevelTicks<Block> ticks;
        List<Integer> schedule;
        List<List<Integer>> events;

        ProbeLevel() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public long getGameTime() { return time; }
        @Override public BlockState getBlockState(BlockPos pos) {
            if (pos.equals(TORCH)) return state;
            if (pos.equals(support)) return (power ? Blocks.REDSTONE_BLOCK : Blocks.STONE).defaultBlockState();
            return Blocks.AIR.defaultBlockState();
        }
        @Override public boolean setBlock(BlockPos pos, BlockState updated, int flags) {
            if (!TORCH.equals(pos)) throw new AssertionError(pos);
            state = updated;
            return true;
        }
        @Override public LevelTicks<Block> getBlockTicks() { return ticks; }
        @Override public void scheduleTick(BlockPos pos, Block block, int delay) {
            if (!TORCH.equals(pos)) throw new AssertionError(pos);
            schedule.add(delay);
        }
        @Override public void levelEvent(int kind, BlockPos pos, int data) {
            if (!TORCH.equals(pos)) throw new AssertionError(pos);
            events.add(List.of(kind, data));
        }
    }

    private static ProbeLevel newLevel(BlockState state, BlockPos support) throws Exception {
        var field = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        field.setAccessible(true);
        var result = (ProbeLevel)((sun.misc.Unsafe)field.get(null)).allocateInstance(ProbeLevel.class);
        result.state = state;
        result.support = support;
        result.ticks = new LevelTicks<>(ignored -> true);
        result.schedule = new ArrayList<>();
        result.events = new ArrayList<>();
        return result;
    }

    private static List<Object> trace(BlockState initial, BlockPos support, int[] edges) throws Exception {
        var level = newLevel(initial, support);
        var torch = initial.getBlock();
        var neighbor = RedstoneTorchBlock.class.getDeclaredMethod("neighborChanged", BlockState.class,
            Level.class, BlockPos.class, Block.class, Orientation.class, boolean.class);
        neighbor.setAccessible(true);
        var tick = RedstoneTorchBlock.class.getDeclaredMethod("tick", BlockState.class,
            ServerLevel.class, BlockPos.class, RandomSource.class);
        tick.setAccessible(true);
        var states = new ArrayList<List<Object>>();
        var random = RandomSource.create(0);
        for (int i = 0; i < edges.length; i++) {
            var off = edges[i];
            level.power = true;
            level.time = off - 2;
            neighbor.invoke(torch, level.state, level, TORCH, Blocks.REDSTONE_BLOCK, null, false);
            level.time = off;
            tick.invoke(torch, level.state, level, TORCH, random);
            states.add(List.of(off, level.state.getValue(RedstoneTorchBlock.LIT)));
            if (i < edges.length - 1) {
                level.power = false;
                level.time = off + 2;
                tick.invoke(torch, level.state, level, TORCH, random);
                states.add(List.of(level.time, level.state.getValue(RedstoneTorchBlock.LIT)));
            }
        }
        int last = edges[edges.length - 1];
        level.power = false;
        level.time = last + RedstoneTorchBlock.RESTART_DELAY;
        tick.invoke(torch, level.state, level, TORCH, random);
        states.add(List.of(level.time, level.state.getValue(RedstoneTorchBlock.LIT)));
        return List.of(states, level.schedule, level.events);
    }

    private static void writeSupport(Path output, byte[] support) throws Exception {
        var pages = new LinkedHashMap<String,Integer>();
        var directory = new ByteArrayOutputStream();
        var pool = new ByteArrayOutputStream();
        for (int at = 0; at < support.length; at += 16) {
            byte[] page = Arrays.copyOfRange(support, at, at + 16);
            String key = Base64.getEncoder().encodeToString(page);
            var index = pages.get(key);
            if (index == null) {
                index = pages.size();
                if (index == 256) throw new IllegalStateException("torch support needs wider page indexes");
                pages.put(key, index);
                pool.writeBytes(page);
            }
            directory.write(index);
        }
        directory.writeBytes(pool.toByteArray());
        Files.write(output.resolve("redstone_torch_support.bin"), directory.toByteArray());
        var metadata = new LinkedHashMap<String,Object>();
        metadata.put("window", RedstoneTorchBlock.RECENT_TOGGLE_TIMER);
        metadata.put("maximum", RedstoneTorchBlock.MAX_RECENT_TOGGLES);
        metadata.put("restart", RedstoneTorchBlock.RESTART_DELAY);
        metadata.put("minecraft", "26.1");
        metadata.put("protocol", 775);
        var delay = RedstoneTorchBlock.class.getDeclaredField("TOGGLE_DELAY");
        delay.setAccessible(true);
        metadata.put("delay", delay.getInt(null));
        metadata.put("burnout_event", LevelEvent.REDSTONE_TORCH_BURNOUT);
        metadata.put("state_count", support.length);
        metadata.put("native_sha256", HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(support)));
        metadata.put("support_page_bits", 4);
        Files.writeString(output.resolve("redstone_torches.json"), new Gson().toJson(metadata) + "\n");
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var output = Path.of(args[0]);
        var result = new LinkedHashMap<String,Object>();
        var variants = new ArrayList<Object>();
        for (var block : List.of(Blocks.REDSTONE_TORCH, Blocks.REDSTONE_WALL_TORCH)) {
            for (var state : block.getStateDefinition().getPossibleStates()) {
                var weak = new ArrayList<Integer>();
                var strong = new ArrayList<Integer>();
                for (var toward : Direction.values()) {
                    weak.add(state.getSignal(EmptyBlockGetter.INSTANCE, TORCH, toward));
                    strong.add(state.getDirectSignal(EmptyBlockGetter.INSTANCE, TORCH, toward));
                }
                Direction support = block == Blocks.REDSTONE_TORCH ? Direction.DOWN :
                    state.getValue(RedstoneWallTorchBlock.FACING).getOpposite();
                variants.add(List.of(Block.getId(state), support.getName(), state.getValue(RedstoneTorchBlock.LIT),
                    weak, strong, state.getLightEmission(), Block.getId(state.cycle(RedstoneTorchBlock.LIT))));
            }
        }
        result.put("states", variants);
        result.put("window", RedstoneTorchBlock.RECENT_TOGGLE_TIMER);
        result.put("maximum", RedstoneTorchBlock.MAX_RECENT_TOGGLES);
        result.put("restart", RedstoneTorchBlock.RESTART_DELAY);
        var stand = Blocks.REDSTONE_TORCH.defaultBlockState();
        var wall = Blocks.REDSTONE_WALL_TORCH.defaultBlockState().setValue(RedstoneWallTorchBlock.FACING, Direction.EAST);
        result.put("fast", trace(stand, TORCH.below(), new int[]{2,6,10,14,18,22,26,30}));
        result.put("inclusive", trace(wall, TORCH.west(), new int[]{2,10,18,26,34,42,50,62}));
        result.put("expired", trace(wall, TORCH.west(), new int[]{2,10,18,26,34,42,50,63}));

        var registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var codec = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(), registry);
        codec.encode(buffer, new ClientboundLevelEventPacket(LevelEvent.REDSTONE_TORCH_BURNOUT, TORCH, 0, false));
        result.put("burnout", List.of(LevelEvent.REDSTONE_TORCH_BURNOUT, ByteBufUtil.hexDump(buffer)));
        buffer.release();
        Files.writeString(output.resolve("redstone-torches-native.json"), new Gson().toJson(result) + "\n");

        byte[] support = new byte[Block.BLOCK_STATE_REGISTRY.size()];
        for (int i = 0; i < support.length; i++) {
            var state = Block.stateById(i);
            int mask = state.isFaceSturdy(EmptyBlockGetter.INSTANCE, TORCH, Direction.UP, SupportType.CENTER) ? 2 : 0;
            for (var face : Direction.Plane.HORIZONTAL) {
                if (state.isFaceSturdy(EmptyBlockGetter.INSTANCE, TORCH, face)) mask |= 1 << face.ordinal();
            }
            support[i] = (byte)mask;
        }
        writeSupport(output, support);
    }
}
