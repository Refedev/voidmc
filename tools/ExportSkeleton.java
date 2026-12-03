/* Query the Java 26.1 bow goal, actor metadata, projectile math and spawn predicates. */
import com.google.gson.Gson;
import com.mojang.datafixers.util.Pair;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.Packet;
import net.minecraft.network.protocol.game.*;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.sounds.SoundEvents;
import net.minecraft.sounds.SoundSource;
import net.minecraft.util.RandomSource;
import net.minecraft.world.Difficulty;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.ai.attributes.Attributes;
import net.minecraft.world.entity.ai.attributes.DefaultAttributes;
import net.minecraft.world.entity.ai.control.LookControl;
import net.minecraft.world.entity.ai.control.MoveControl;
import net.minecraft.world.entity.ai.goal.RangedBowAttackGoal;
import net.minecraft.world.entity.ai.navigation.GroundPathNavigation;
import net.minecraft.world.entity.ai.navigation.PathNavigation;
import net.minecraft.world.entity.ai.sensing.Sensing;
import net.minecraft.world.entity.monster.skeleton.Skeleton;
import net.minecraft.world.entity.projectile.arrow.AbstractArrow;
import net.minecraft.world.entity.projectile.arrow.Arrow;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.NaturalSpawner;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.levelgen.LegacyRandomSource;
import net.minecraft.world.phys.Vec3;

public final class ExportSkeleton {
    private static final int ID = 312;

    private static final class World extends ServerLevel {
        Difficulty difficulty;
        World() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public Difficulty getDifficulty() { return difficulty; }
    }

    private static final class Navigation extends GroundPathNavigation {
        boolean walking;
        Navigation(Mob actor, Level world) { super(actor, world); }
        @Override public boolean moveTo(Entity target, double speed) { walking = true; return true; }
        @Override public void stop() { walking = false; }
    }

    private static final class Sight extends Sensing {
        boolean visible;
        Sight(Mob actor) { super(actor); }
        @Override public boolean hasLineOfSight(Entity target) { return visible; }
    }

    private static final class Archer extends Skeleton {
        int tick, start, shots;
        boolean aggressive, using;
        double distance;
        ItemStack bow;
        LivingEntity target;
        Navigation path;
        Sight sight;
        MoveControl move;
        LookControl look;
        Archer(Level level) { super(EntityType.SKELETON, level); }
        @Override public LivingEntity getTarget() { return target; }
        @Override public double distanceToSqr(double x, double y, double z) { return distance; }
        @Override public Sensing getSensing() { return sight; }
        @Override public PathNavigation getNavigation() { return path; }
        @Override public MoveControl getMoveControl() { return move; }
        @Override public LookControl getLookControl() { return look; }
        @Override public void lookAt(Entity target, float yaw, float pitch) {}
        @Override public ItemStack getItemInHand(InteractionHand hand) { return hand == InteractionHand.MAIN_HAND ? bow : ItemStack.EMPTY; }
        @Override public ItemStack getItemBySlot(EquipmentSlot slot) { return slot == EquipmentSlot.MAINHAND ? bow : ItemStack.EMPTY; }
        @Override public boolean isUsingItem() { return using; }
        @Override public int getTicksUsingItem() { return tick - start; }
        @Override public void startUsingItem(InteractionHand hand) { start = tick; using = true; }
        @Override public void stopUsingItem() { using = false; }
        @Override public void setAggressive(boolean value) { aggressive = value; }
        @Override public void performRangedAttack(LivingEntity target, float pull) {
            if (pull != 1F) throw new AssertionError(pull);
            shots++;
        }
    }

    private static final double[] DRAWS = {.62, .19, .23, .57, .49, .81, .73, .17};

    private static final class Draw extends LegacyRandomSource {
        int used;
        Draw() { super(0L); }
        @Override public float nextFloat() { return .5F; }
        @Override public double nextDouble() { return DRAWS[used++]; }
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

    private static Object trace(Archer actor, int interval, boolean obstruction) throws Exception {
        var goal = new RangedBowAttackGoal<>(actor, 1D, interval, 15F);
        var seeTime = field(RangedBowAttackGoal.class, "seeTime");
        var strafe = field(RangedBowAttackGoal.class, "strafingTime");
        var reverse = field(RangedBowAttackGoal.class, "strafingBackwards");
        actor.shots = 0;
        actor.using = false;
        goal.start();
        var rows = new ArrayList<Object>();
        for (int tick = 0; tick < 130; tick++) {
            actor.tick = tick;
            actor.distance = tick < 24 ? 25D : tick < 27 ? 200D : 81D;
            actor.sight.visible = !obstruction || tick < 10 || tick >= 78;
            goal.tick();
            rows.add(List.of(actor.using, actor.shots, actor.path.walking, seeTime.getInt(goal),
                             strafe.getInt(goal), reverse.getBoolean(goal)));
        }
        goal.stop();
        if (actor.using || actor.aggressive) throw new IllegalStateException("goal did not clear state");
        return rows;
    }

    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var lookup = VanillaRegistries.createLookup();
        for (var pending : BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup)) pending.apply();
        var unsafe = (sun.misc.Unsafe) field(sun.misc.Unsafe.class, "theUnsafe").get(null);
        var world = (World) unsafe.allocateInstance(World.class);
        var actor = (Archer) unsafe.allocateInstance(Archer.class);
        field(Entity.class, "position").set(actor, Vec3.ZERO);
        actor.bow = new ItemStack(Items.BOW);
        actor.target = actor;
        actor.path = (Navigation) unsafe.allocateInstance(Navigation.class);
        actor.sight = new Sight(actor);
        actor.look = new LookControl(actor);
        actor.move = new MoveControl(actor);
        field(Entity.class, "random").set(actor, new Draw());
        var hardMethod = Skeleton.class.getSuperclass().getDeclaredMethod("getHardAttackInterval");
        var otherMethod = Skeleton.class.getSuperclass().getDeclaredMethod("getAttackInterval");
        hardMethod.setAccessible(true);
        otherMethod.setAccessible(true);
        int hard = (int) hardMethod.invoke(actor), normal = (int) otherMethod.invoke(actor);
        var result = new LinkedHashMap<String, Object>();
        result.put("ticks", List.of(normal, hard));
        result.put("traces", List.of(trace(actor, normal, false), trace(actor, hard, false), trace(actor, hard, true)));
        var aggressive = (EntityDataAccessor<Byte>) field(Mob.class, "DATA_MOB_FLAGS_ID").get(null);
        var use = (EntityDataAccessor<Byte>) field(LivingEntity.class, "DATA_LIVING_ENTITY_FLAGS").get(null);
        result.put("keys", List.of(aggressive.id(), use.id()));
        result.put("metadata", wire(new ClientboundSetEntityDataPacket(ID, List.of(
            SynchedEntityData.DataValue.create(aggressive, (byte) 4), SynchedEntityData.DataValue.create(use, (byte) 1)))));
        result.put("equipment", wire(new ClientboundSetEquipmentPacket(ID, List.of(Pair.of(EquipmentSlot.MAINHAND, actor.bow)))));
        result.put("sound", List.of(BuiltInRegistries.SOUND_EVENT.getKey(SoundEvents.SKELETON_SHOOT).toString(),
                                   SoundSource.HOSTILE.ordinal(), SoundEvents.SKELETON_SHOOT.getRange(1F)));
        var type = EntityType.SKELETON;
        var attrs = DefaultAttributes.getSupplier(type);
        result.put("attributes", List.of(attrs.getBaseValue(Attributes.MAX_HEALTH), attrs.getBaseValue(Attributes.MOVEMENT_SPEED),
            attrs.getBaseValue(Attributes.FOLLOW_RANGE), attrs.getBaseValue(Attributes.GRAVITY), attrs.getBaseValue(Attributes.STEP_HEIGHT),
            attrs.getBaseValue(Attributes.JUMP_STRENGTH)));
        result.put("dimensions", List.of(type.getDimensions().width(), type.getDimensions().height(), type.getDimensions().eyeHeight()));
        var flight = new ArrayList<Object>();
        for (var difficulty : Difficulty.values()) {
            world.difficulty = difficulty;
            var arrow = (Arrow) unsafe.allocateInstance(Arrow.class);
            field(Entity.class, "level").set(arrow, world);
            var draw = new Draw();
            field(Entity.class, "random").set(arrow, draw);
            arrow.setBaseDamageFromMob(1F);
            var velocity = arrow.getMovementToShoot(3, -0.27D, -5.5D, 1.6F, 14F - 4F * difficulty.getId());
            if (draw.used != DRAWS.length) throw new IllegalStateException("projectile RNG changed");
            flight.add(List.of(difficulty.getId(), velocity.x, velocity.y, velocity.z, field(AbstractArrow.class, "baseDamage").getDouble(arrow)));
        }
        result.put("flight", flight);
        result.put("draws", DRAWS);
        var differences = new ArrayList<Object>();
        for (int i = 0; i < Block.BLOCK_STATE_REGISTRY.size(); i++) {
            var state = Block.BLOCK_STATE_REGISTRY.byId(i);
            var empty = EmptyBlockGetter.INSTANCE;
            boolean floor = state.isValidSpawn(empty, BlockPos.ZERO, type);
            boolean open = NaturalSpawner.isValidEmptySpawnBlock(empty, BlockPos.ZERO, state, state.getFluidState(), type);
            boolean zombieFloor = state.isValidSpawn(empty, BlockPos.ZERO, EntityType.ZOMBIE);
            boolean zombieOpen = NaturalSpawner.isValidEmptySpawnBlock(empty, BlockPos.ZERO, state, state.getFluidState(), EntityType.ZOMBIE);
            if (floor != zombieFloor || open != zombieOpen) differences.add(List.of(i, floor, open));
        }
        result.put("spawn_differences", differences);
        Files.writeString(Path.of(args[0], "native-skeleton.json"), new Gson().toJson(result));
    }
}
