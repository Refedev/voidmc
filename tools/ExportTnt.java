/* Extract Java 26.1 primed TNT metadata, native packets and tick math. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.Packet;
import net.minecraft.network.protocol.game.*;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.EntityDataSerializers;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.sounds.SoundEvents;
import net.minecraft.sounds.SoundSource;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.item.PrimedTnt;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.TntBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.Vec3;

public final class ExportTnt {
    private static final int ID = 261;
    private static final UUID UUID_VALUE = UUID.fromString("d41e6c5a-7b40-4a43-9a6a-fcdf3fd94cf0");
    private static final Vec3 START = new Vec3(1.5, 64.0, 3.5);
    private static final Vec3 VELOCITY = new Vec3(-.02, .20000000298023224D, 0D);

    private static final class World extends ServerLevel {
        World() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
    }

    private static final class Actor extends PrimedTnt {
        Vec3 point;
        boolean floor, landed;
        int fuse;
        Actor(Level level) { super(EntityType.TNT, level); }
        @Override public void handlePortal() {}
        @Override public boolean isNoGravity() { return false; }
        @Override public int getFuse() { return fuse; }
        @Override public void setFuse(int value) { fuse = value; }
        @Override public boolean onGround() { return landed; }
        @Override public void applyEffectsFromBlocks() {}
        @Override protected boolean updateFluidInteraction() { return false; }
        @Override public void move(MoverType type, Vec3 motion) {
            landed = floor && point.y + motion.y < 64.;
            point = point.add(motion.x, landed ? 64. - point.y : motion.y, motion.z);
            if (landed) Blocks.STONE.updateEntityMovementAfterFallOn(level(), this);
        }
        double gravity() { return super.getDefaultGravity(); }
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

    private static List<Double> vector(Vec3 v) { return List.of(v.x, v.y, v.z); }

    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var unsafe = (sun.misc.Unsafe) field(sun.misc.Unsafe.class, "theUnsafe").get(null);
        var world = (World) unsafe.allocateInstance(World.class);
        var actor = (Actor) unsafe.allocateInstance(Actor.class);
        field(Entity.class, "level").set(actor, world);
        var fuse = (EntityDataAccessor<Integer>) field(PrimedTnt.class, "DATA_FUSE_ID").get(null);
        var block = (EntityDataAccessor<BlockState>) field(PrimedTnt.class, "DATA_BLOCK_STATE_ID").get(null);
        var blockState = Blocks.TNT.defaultBlockState();
        var rows = new LinkedHashMap<String, Object>();
        rows.put("fuse", field(PrimedTnt.class, "DEFAULT_FUSE_TIME").getShort(null));
        rows.put("radius", field(PrimedTnt.class, "DEFAULT_EXPLOSION_POWER").getFloat(null));
        rows.put("gravity", actor.gravity());
        rows.put("type", BuiltInRegistries.ENTITY_TYPE.getId(EntityType.TNT));
        rows.put("interval", EntityType.TNT.updateInterval());
        var dimensions = EntityType.TNT.getDimensions();
        rows.put("dimensions", List.of(dimensions.width(), dimensions.height()));
        rows.put("states", List.of(Block.getId(blockState), Block.getId(blockState.setValue(TntBlock.UNSTABLE, true))));
        rows.put("metadata", List.of(fuse.id(), EntityDataSerializers.getSerializedId(fuse.serializer()),
                                    block.id(), EntityDataSerializers.getSerializedId(block.serializer())));
        rows.put("sound", List.of(BuiltInRegistries.SOUND_EVENT.getKey(SoundEvents.TNT_PRIMED).toString(),
                                  SoundSource.BLOCKS.ordinal(), SoundEvents.TNT_PRIMED.getRange(1F)));
        rows.put("wire", List.of(wire(new ClientboundAddEntityPacket(ID, UUID_VALUE, START.x, START.y, START.z,
                      0F, 0F, EntityType.TNT, 0, VELOCITY, 0D)),
            wire(new ClientboundSetEntityDataPacket(ID, List.of(
                 SynchedEntityData.DataValue.create(fuse, 23), SynchedEntityData.DataValue.create(block, blockState))))));
        rows.put("start", vector(START));
        rows.put("velocity", vector(VELOCITY));
        var traces = new ArrayList<Object>();
        for (boolean floor : new boolean[]{false, true}) {
            actor.floor = floor;
            actor.point = START;
            actor.fuse = 80;
            actor.landed = false;
            actor.setDeltaMovement(VELOCITY);
            var ticks = new ArrayList<Object>();
            for (int i = 0; i < 16; i++) {
                actor.tick();
                ticks.add(List.of(actor.fuse, vector(actor.point), vector(actor.getDeltaMovement()), actor.landed));
            }
            traces.add(ticks);
        }
        rows.put("traces", traces);
        Files.writeString(Path.of(args[0], "native-tnt.json"), new Gson().toJson(rows));
    }
}
