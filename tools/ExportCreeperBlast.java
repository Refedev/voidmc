/* Probe the pinned 26.1 explosion packets, block ray results and creeper goal. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.particles.ExplosionParticleInfo;
import net.minecraft.core.particles.ParticleTypes;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.Packet;
import net.minecraft.network.protocol.game.*;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.sounds.SoundEvents;
import net.minecraft.sounds.SoundSource;
import net.minecraft.util.random.WeightedList;
import net.minecraft.world.damagesource.DamageSource;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.ai.attributes.Attributes;
import net.minecraft.world.entity.ai.attributes.DefaultAttributes;
import net.minecraft.world.entity.ai.goal.SwellGoal;
import net.minecraft.world.entity.ai.navigation.GroundPathNavigation;
import net.minecraft.world.entity.ai.navigation.PathNavigation;
import net.minecraft.world.entity.ai.sensing.Sensing;
import net.minecraft.world.entity.monster.Creeper;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.*;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.levelgen.LegacyRandomSource;
import net.minecraft.world.level.material.FluidState;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

public final class ExportCreeperBlast {
    private static final Vec3 ORIGIN = new Vec3(.35, 64.2, .6);

    private static final class World extends ServerLevel {
        int scenario;
        World() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public boolean isInWorldBounds(BlockPos pos) { return pos.getY() >= -64 && pos.getY() < 320; }
        @Override public BlockState getBlockState(BlockPos pos) {
            int x = pos.getX(), y = pos.getY(), z = pos.getZ();
            if (scenario == 2 && x == 0 && y == 64 && z == 0) return Blocks.WATER.defaultBlockState();
            if (scenario == 1 && x == 2 && y >= 64 && y < 66 && Math.abs(z) <= 2) return Blocks.STONE.defaultBlockState();
            return (y < 64 ? Blocks.DIRT : Blocks.AIR).defaultBlockState();
        }
        @Override public FluidState getFluidState(BlockPos pos) { return getBlockState(pos).getFluidState(); }
    }

    private static final class Navigation extends GroundPathNavigation {
        Navigation(Mob actor, Level world) { super(actor, world); }
        @Override public void stop() {}
    }

    private static final class Sight extends Sensing {
        boolean visible;
        Sight(Mob actor) { super(actor); }
        @Override public boolean hasLineOfSight(Entity actor) { return visible; }
    }

    private static final class Actor extends Creeper {
        LivingEntity target;
        PathNavigation path;
        Sight sight;
        int direction;
        double distance;
        Actor(Level world) { super(EntityType.CREEPER, world); }
        @Override public boolean isDeadOrDying() { return false; }
        @Override public boolean isDescending() { return false; }
        @Override public ItemStack getItemBySlot(EquipmentSlot slot) { return ItemStack.EMPTY; }
        @Override public LivingEntity getTarget() { return target; }
        @Override public PathNavigation getNavigation() { return path; }
        @Override public Sensing getSensing() { return sight; }
        @Override public double distanceToSqr(Entity actor) { return distance; }
        @Override public int getSwellDir() { return direction; }
        @Override public void setSwellDir(int value) { direction = value; }
    }

    private static Field field(Class<?> owner, String name) throws Exception {
        var field = owner.getDeclaredField(name);
        field.setAccessible(true);
        return field;
    }

    private static String wire(Packet<? super ClientGamePacketListener> packet) {
        var registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var protocol = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        var out = new RegistryFriendlyByteBuf(Unpooled.buffer(), registry);
        try {
            protocol.encode(out, packet);
            return ByteBufUtil.hexDump(out);
        } finally { out.release(); }
    }

    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var unsafe = (sun.misc.Unsafe) field(sun.misc.Unsafe.class, "theUnsafe").get(null);
        var world = (World) unsafe.allocateInstance(World.class);
        var actor = (Actor) unsafe.allocateInstance(Actor.class);
        actor.path = (Navigation) unsafe.allocateInstance(Navigation.class);
        actor.sight = new Sight(actor);
        actor.target = actor;
        field(Entity.class, "level").set(actor, world);
        var dummy = (DamageSource) unsafe.allocateInstance(DamageSource.class);
        var calculator = new ExplosionDamageCalculator();
        var positions = ServerExplosion.class.getDeclaredMethod("calculateExplodedPositions");
        positions.setAccessible(true);
        var result = new LinkedHashMap<String, Object>();
        var rays = new ArrayList<Object>();
        for (int scenario = 0; scenario < 3; scenario++) {
            world.scenario = scenario;
            for (float radius : new float[]{3, 6}) {
                field(Level.class, "random").set(world, new LegacyRandomSource(871L));
                var blast = new ServerExplosion(world, null, dummy, calculator, ORIGIN, radius, false,
                                                Explosion.BlockInteraction.DESTROY_WITH_DECAY);
                var found = (List<BlockPos>) positions.invoke(blast);
                var destroyed = found.stream().filter(pos -> !world.getBlockState(pos).isAir())
                    .map(pos -> List.of(pos.getX(), pos.getY(), pos.getZ()))
                    .sorted(Comparator.comparingInt((List<Integer> pos) -> pos.get(0))
                        .thenComparingInt(pos -> pos.get(1)).thenComparingInt(pos -> pos.get(2))).toList();
                rays.add(List.of(scenario, radius, found.size(), destroyed));
            }
        }
        result.put("rays", rays);
        var impacts = new ArrayList<Object>();
        for (int scenario = 0; scenario < 3; scenario++) {
            world.scenario = scenario;
            var blast = new ServerExplosion(world, null, dummy, calculator, ORIGIN, 3F, false, Explosion.BlockInteraction.KEEP);
            for (double x : new double[]{1.5, 2.6, 3.35, 5.5}) {
                var box = new AABB(x-.3, 64, .3, x+.3, 65.8, .9);
                field(Entity.class, "position").set(actor, new Vec3(x, 64, .6));
                field(Entity.class, "bb").set(actor, box);
                float seen = ServerExplosion.getSeenPercent(ORIGIN, actor);
                impacts.add(List.of(scenario, x, seen, calculator.getEntityDamageAmount(blast, actor, seen)));
            }
        }
        result.put("impacts", impacts);
        var geo = new ArrayList<Object>();
        byte[] attenuation = new byte[Block.BLOCK_STATE_REGISTRY.size()];
        var index = new LinkedHashMap<Float, Integer>();
        index.put(0F, 0);
        var different = new ArrayList<Object>();
        for (int i = 0; i < attenuation.length; i++) {
            var state = Block.BLOCK_STATE_REGISTRY.byId(i);
            var fluid = state.getFluidState();
            float cost = calculator.getBlockExplosionResistance(null, world, BlockPos.ZERO, state, fluid)
                .map(value -> (value + .3F) * .3F).orElse(0F);
            int id = index.computeIfAbsent(cost, ignored -> index.size());
            if (id >= 256) throw new IllegalStateException("Resistance table exceeds one byte");
            attenuation[i] = (byte) id;
            var empty = EmptyBlockGetter.INSTANCE;
            boolean floor = state.isValidSpawn(empty, BlockPos.ZERO, EntityType.CREEPER);
            boolean open = NaturalSpawner.isValidEmptySpawnBlock(empty, BlockPos.ZERO, state, fluid, EntityType.CREEPER);
            if (floor != state.isValidSpawn(empty, BlockPos.ZERO, EntityType.ZOMBIE)
                    || open != NaturalSpawner.isValidEmptySpawnBlock(empty, BlockPos.ZERO, state, fluid, EntityType.ZOMBIE)) {
                different.add(List.of(i, floor, open));
            }
        }
        result.put("attenuation", index.keySet());
        result.put("spawn_differences", different);
        var type = EntityType.CREEPER;
        var attrs = DefaultAttributes.getSupplier(type);
        result.put("attributes", List.of(attrs.getBaseValue(Attributes.MAX_HEALTH), attrs.getBaseValue(Attributes.MOVEMENT_SPEED),
            attrs.getBaseValue(Attributes.FOLLOW_RANGE), attrs.getBaseValue(Attributes.GRAVITY), attrs.getBaseValue(Attributes.STEP_HEIGHT),
            attrs.getBaseValue(Attributes.JUMP_STRENGTH)));
        result.put("dimensions", List.of(type.getDimensions().width(), type.getDimensions().height(), type.getDimensions().eyeHeight()));
        result.put("fuse_ticks", field(Creeper.class, "DEFAULT_MAX_SWELL").getShort(null));
        result.put("radius", field(Creeper.class, "DEFAULT_EXPLOSION_RADIUS").getByte(null));
        var swell = (EntityDataAccessor<Integer>) field(Creeper.class, "DATA_SWELL_DIR").get(null);
        var charged = (EntityDataAccessor<Boolean>) field(Creeper.class, "DATA_IS_POWERED").get(null);
        var ignited = (EntityDataAccessor<Boolean>) field(Creeper.class, "DATA_IS_IGNITED").get(null);
        result.put("keys", List.of(swell.id(), charged.id(), ignited.id()));
        result.put("swell_wire", wire(new ClientboundSetEntityDataPacket(312, List.of(
            SynchedEntityData.DataValue.create(swell, 1), SynchedEntityData.DataValue.create(charged, true),
            SynchedEntityData.DataValue.create(ignited, false)))));
        var goal = new SwellGoal(actor);
        var goalCases = new ArrayList<Object>();
        for (int direction : new int[]{-1, 1}) {
            for (double distance : new double[]{8.999, 9., 49., 49.001}) {
                for (boolean visible : new boolean[]{false, true}) {
                    actor.distance = distance;
                    actor.direction = direction;
                    actor.sight.visible = visible;
                    boolean use = goal.canUse();
                    if (use) {
                        goal.start();
                        goal.tick();
                        goal.stop();
                    }
                    goalCases.add(List.of(direction, distance, visible, use, actor.direction));
                }
            }
        }
        result.put("goal", goalCases);
        var particles = (WeightedList<ExplosionParticleInfo>) field(Level.class, "DEFAULT_EXPLOSION_BLOCK_PARTICLES").get(null);
        var small = ParticleTypes.EXPLOSION;
        var large = ParticleTypes.EXPLOSION_EMITTER;
        var sound = SoundEvents.GENERIC_EXPLODE;
        result.put("particles", List.of(BuiltInRegistries.PARTICLE_TYPE.getId(small), BuiltInRegistries.PARTICLE_TYPE.getId(large)));
        result.put("cloud", particles.unwrap().stream().map(row -> List.of(
            BuiltInRegistries.PARTICLE_TYPE.getId(row.value().particle().getType()), row.value().scaling(), row.value().speed(), row.weight())).toList());
        result.put("sound_holder", BuiltInRegistries.SOUND_EVENT.getId(sound.value()) + 1);
        result.put("prime_sound", List.of(BuiltInRegistries.SOUND_EVENT.getKey(SoundEvents.CREEPER_PRIMED).toString(), SoundSource.HOSTILE.ordinal()));
        result.put("packets", List.of(
            wire(new ClientboundExplodePacket(ORIGIN, 3F, 173, Optional.of(new Vec3(.2, .4, -.3)), large, sound, particles)),
            wire(new ClientboundExplodePacket(ORIGIN, .5F, 0, Optional.empty(), small, sound, WeightedList.of()))));
        Files.write(Path.of(args[0], "blast-resistance.bin"), attenuation);
        Files.writeString(Path.of(args[0], "native-creeper-blast.json"), new Gson().toJson(result));
    }
}
