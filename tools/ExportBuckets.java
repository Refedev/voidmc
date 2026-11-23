/* Development-only export of 26.1 bucket outcomes with controlled Level inputs. */
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.*;
import net.minecraft.core.particles.ParticleOptions;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.sounds.*;
import net.minecraft.tags.FluidTags;
import net.minecraft.util.RandomSource;
import net.minecraft.world.attribute.*;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.item.*;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.gameevent.GameEvent;
import net.minecraft.world.level.levelgen.LegacyRandomSource;
import net.minecraft.world.level.material.*;
import net.minecraft.world.phys.*;
import net.minecraft.world.phys.shapes.CollisionContext;

public final class ExportBuckets {
    private static final class ProbeWorld extends ServerLevel {
        Map<BlockPos, BlockState> blocks;
        List<String> sounds, particles;
        RandomSource random;
        EnvironmentAttributeSystem environment;
        int edits, ticks, gameEvents;

        ProbeWorld() { super(null, null, null, null, null, null, false, 0, List.of(), false); }
        @Override public EnvironmentAttributeSystem environmentAttributes() { return environment; }
        @Override public RandomSource getRandom() { return random; }
        @Override public BlockState getBlockState(BlockPos position) {
            return blocks.getOrDefault(position, Blocks.AIR.defaultBlockState());
        }
        @Override public FluidState getFluidState(BlockPos position) { return getBlockState(position).getFluidState(); }
        @Override public boolean setBlock(BlockPos position, BlockState state, int flags) {
            edits++;
            return blocks.put(position, state) != state;
        }
        @Override public boolean destroyBlock(BlockPos position, boolean drops) {
            return blocks.remove(position) != null;
        }
        @Override public void scheduleTick(BlockPos pos, Fluid fluid, int delay) { ticks++; }
        @Override public void gameEvent(Holder<GameEvent> event, Vec3 position, GameEvent.Context context) { gameEvents++; }
        @Override public void playSound(Entity source, BlockPos position, SoundEvent sound, SoundSource category,
                                       float volume, float pitch) {
            sounds.add(BuiltInRegistries.SOUND_EVENT.getKey(sound) + " " + category.ordinal() + " "
                + volume + " " + pitch + " " + sound.getRange(volume));
        }
        @Override public void addParticle(ParticleOptions particle, double x, double y, double z,
                                          double dx, double dy, double dz) {
            particles.add(BuiltInRegistries.PARTICLE_TYPE.getKey(particle.getType()).toString());
        }
    }

    private static void bind(Fluid fluid, Object tag) throws Exception {
        var holder = BuiltInRegistries.FLUID.wrapAsHolder(fluid);
        Method bindTags = holder.getClass().getDeclaredMethod("bindTags", Collection.class);
        bindTags.setAccessible(true);
        bindTags.invoke(holder, List.of(tag));
    }

    private static void reset(ProbeWorld world, BlockPos pos, BlockState state) {
        world.blocks.clear();
        world.sounds.clear();
        world.particles.clear();
        world.edits = world.ticks = world.gameEvents = 0;
        world.blocks.put(pos, state);
    }

    private static void exportTargets(Path output, ProbeWorld world, BucketItem water, BucketItem lava,
                                      BlockPos pos) throws Exception {
        int size = Block.BLOCK_STATE_REGISTRY.size();
        byte[] targets = new byte[(size + 1) / 2];
        var waterOverrides = new ArrayList<String>();
        int[] waterCases = new int[4];
        int lavaCases = 0;
        int containers = 0;
        var normal = EnvironmentAttributeSystem.builder().build();
        var hot = EnvironmentAttributeSystem.builder().addConstantLayer(EnvironmentAttributeMap.builder()
            .set(EnvironmentAttributes.WATER_EVAPORATES, true).build()).build();
        world.random = new LegacyRandomSource(12);
        var waterSource = Blocks.WATER.defaultBlockState();
        var lavaSource = Blocks.LAVA.defaultBlockState();
        for (int id = 0; id < size; id++) {
            var before = Block.stateById(id);
            if (Block.getId(before) != id) throw new AssertionError("non-contiguous state table");
            world.environment = normal;
            reset(world, pos, before);
            boolean accepted = water.emptyContents(null, world, pos, null);
            var after = world.getBlockState(pos);
            int waterResult;
            if (!accepted && after == before) waterResult = 0;
            else if (accepted && after == waterSource) waterResult = 1;
            else if (accepted && after == before) waterResult = 3;
            else if (accepted && before.getBlock() == after.getBlock()
                    && before.hasProperty(BlockStateProperties.WATERLOGGED)
                    && after.getValue(BlockStateProperties.WATERLOGGED)) {
                waterResult = 2;
                if (after != before.setValue(BlockStateProperties.WATERLOGGED, true))
                    waterOverrides.add(id + " " + Block.getId(after) + " | " + String.join(" | ", world.sounds));
            }
            else throw new AssertionError("unmapped water outcome " + id + " -> " + Block.getId(after));
            if (world.blocks.size() != 1) throw new AssertionError("water wrote a second cell at " + id);
            waterCases[waterResult]++;

            reset(world, pos, before);
            accepted = lava.emptyContents(null, world, pos, null);
            after = world.getBlockState(pos);
            if (after != (accepted ? lavaSource : before) || world.blocks.size() != 1)
                throw new AssertionError("unmapped lava outcome " + id + " -> " + Block.getId(after));
            int flags = waterResult;
            if (accepted) { flags |= 4; lavaCases++; }
            if (before.getBlock() instanceof LiquidBlockContainer) { flags |= 8; containers++; }
            targets[id >> 1] |= (byte) (flags << (4 * (id & 1)));

            world.environment = hot;
            reset(world, pos, before);
            accepted = water.emptyContents(null, world, pos, null);
            if (accepted != (waterResult != 0) || world.getBlockState(pos) != before || world.edits != 0
                    || world.ticks != 0 || world.gameEvents != 0 || world.particles.size() != (accepted ? 8 : 0))
                throw new AssertionError("unmapped evaporation outcome " + id);
        }
        Files.write(output.resolve("bucket-targets.bin"), targets);
        Files.write(output.resolve("bucket-overrides.txt"), waterOverrides);
        Files.writeString(output.resolve("bucket-targets.txt"), size + " " + waterCases[0] + " "
            + waterCases[1] + " " + waterCases[2] + " " + waterCases[3] + " " + lavaCases + " " + containers + "\n");
    }

    private static void exportRays(Path output, ProbeWorld world) throws Exception {
        var records = new ArrayList<String>();
        var fence = new BlockPos(2, 64, 2);
        for (double height : new double[]{65.27, 64.27}) {
            reset(world, fence, Blocks.OAK_FENCE.defaultBlockState());
            world.blocks.put(new BlockPos(2, (int) height, 3), Blocks.WATER.defaultBlockState());
            var start = new Vec3(2.5, height, 0.5);
            var stop = start.add(0, 0, 6);
            var hit = world.clip(new ClipContext(start, stop, ClipContext.Block.OUTLINE,
                ClipContext.Fluid.SOURCE_ONLY, CollisionContext.empty()));
            var at = hit.getBlockPos();
            records.add(height + " " + at.getX() + " " + at.getY() + " " + at.getZ() + " " + hit.getDirection());
        }
        Files.write(output.resolve("bucket-rays.txt"), records);
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        bind(Fluids.WATER, FluidTags.WATER);
        bind(Fluids.FLOWING_WATER, FluidTags.WATER);
        bind(Fluids.LAVA, FluidTags.LAVA);
        bind(Fluids.FLOWING_LAVA, FluidTags.LAVA);
        var access = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        access.setAccessible(true);
        var world = (ProbeWorld) ((sun.misc.Unsafe) access.get(null)).allocateInstance(ProbeWorld.class);
        world.blocks = new HashMap<>();
        world.sounds = new ArrayList<>();
        world.particles = new ArrayList<>();
        var water = (BucketItem) Items.WATER_BUCKET;
        var lava = (BucketItem) Items.LAVA_BUCKET;
        var origin = new BlockPos(-3, 66, 9);
        var slab = Blocks.OAK_SLAB.defaultBlockState();
        var starts = List.of(Blocks.AIR.defaultBlockState(), Blocks.STONE.defaultBlockState(),
            Blocks.DANDELION.defaultBlockState(), slab, Blocks.WATER.defaultBlockState(),
            Blocks.CAMPFIRE.defaultBlockState(), Blocks.SOUL_CAMPFIRE.defaultBlockState(),
            slab.setValue(BlockStateProperties.WATERLOGGED, true),
            Blocks.CANDLE.defaultBlockState().setValue(BlockStateProperties.LIT, true),
            slab.setValue(BlockStateProperties.SLAB_TYPE, net.minecraft.world.level.block.state.properties.SlabType.DOUBLE));
        var result = new ArrayList<String>();
        result.add("default " + EnvironmentAttributeSystem.builder().build()
            .getValue(EnvironmentAttributes.WATER_EVAPORATES, origin));
        for (boolean evaporates : new boolean[]{false, true}) {
            var attribute = EnvironmentAttributeMap.builder()
                .set(EnvironmentAttributes.WATER_EVAPORATES, evaporates).build();
            world.environment = EnvironmentAttributeSystem.builder().addConstantLayer(attribute).build();
            for (var item : List.of(water, lava)) {
                for (var state : starts) {
                    for (boolean adjacent : new boolean[]{false, true}) {
                        reset(world, origin, state);
                        world.random = new LegacyRandomSource(12);
                        var hit = adjacent ? new BlockHitResult(Vec3.atCenterOf(origin), Direction.UP, origin, false) : null;
                        boolean ok = item.emptyContents(null, world, origin, hit);
                        result.add(evaporates + " " + (item == water ? "water" : "lava") + " "
                            + Block.getId(state) + " " + adjacent + " " + ok + " "
                            + Block.getId(world.getBlockState(origin)) + " " + Block.getId(world.getBlockState(origin.above()))
                            + " " + world.edits + " " + world.ticks + " " + world.gameEvents + " "
                            + world.particles.size() + " " + (world.particles.isEmpty() ? "-" : world.particles.getFirst())
                            + (world.sounds.isEmpty() ? "" : " | " + String.join(" | ", world.sounds)));
                    }
                }
            }
        }
        var output = Path.of(args[0]);
        Files.write(output.resolve("native-bucket-cases.txt"), result);
        exportTargets(output, world, water, lava, origin);
        exportRays(output, world);
    }
}
