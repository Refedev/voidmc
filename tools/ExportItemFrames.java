/* Native 26.1 item frame support flags, collision geometry and play fixtures. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.UUID;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.Packet;
import net.minecraft.network.protocol.game.*;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.EntityDataSerializers;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.decoration.ItemFrame;
import net.minecraft.world.entity.decoration.HangingEntity;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.DiodeBlock;
import net.minecraft.world.phys.AABB;

public final class ExportItemFrames {
    private static final BlockPos POS = new BlockPos(-5, 64, 7);
    private static final UUID UUID_VALUE = UUID.fromString("01234567-89ab-cdef-0123-456789abcdef");

    private static final class ProbeLevel extends ServerLevel {
        ProbeLevel() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
    }

    private static final class ProbeFrame extends ItemFrame {
        ItemStack testItem;
        int testRotation;
        ProbeFrame(EntityType<? extends ItemFrame> type, ProbeLevel level) { super(type, level); }
        @Override public ItemStack getItem() { return testItem; }
        @Override public int getRotation() { return testRotation; }
    }

    private static List<Double> bounds(AABB box) {
        return List.of(box.minX, box.minY, box.minZ, box.maxX, box.maxY, box.maxZ);
    }

    private static String payload(Packet<? super ClientGamePacketListener> packet, RegistryAccess registry) {
        var codec = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(), registry);
        try {
            codec.encode(buffer, packet);
            return ByteBufUtil.hexDump(buffer);
        } finally {
            buffer.release();
        }
    }

    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var components = VanillaRegistries.createLookup();
        for (var update : BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(components)) update.apply();
        var out = Path.of(args[0]);
        int count = Block.BLOCK_STATE_REGISTRY.size();
        byte[] packed = new byte[(count + 3) / 4];
        for (int id = 0; id < count; id++) {
            var state = Block.stateById(id);
            int value = (state.isSolid() ? 1 : 0) | (DiodeBlock.isDiode(state) ? 2 : 0);
            packed[id / 4] |= (byte)(value << (2 * (id % 4)));
        }
        Files.write(out.resolve("item_frame_support.bin"), packed);

        var field = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        field.setAccessible(true);
        var unsafe = (sun.misc.Unsafe)field.get(null);
        var level = (ProbeLevel)unsafe.allocateInstance(ProbeLevel.class);
        var frameAccessor = ItemFrame.class.getDeclaredField("DATA_ITEM");
        frameAccessor.setAccessible(true);
        var rotationAccessor = ItemFrame.class.getDeclaredField("DATA_ROTATION");
        rotationAccessor.setAccessible(true);
        var faceAccessor = HangingEntity.class.getDeclaredField("DATA_DIRECTION");
        faceAccessor.setAccessible(true);
        var item = (EntityDataAccessor<ItemStack>)frameAccessor.get(null);
        var rotation = (EntityDataAccessor<Integer>)rotationAccessor.get(null);
        var direction = (EntityDataAccessor<Direction>)faceAccessor.get(null);
        var values = new LinkedHashMap<String,Object>();
        values.put("minecraft", "26.1");
        values.put("protocol", 775);
        values.put("types", List.of(
            List.of(BuiltInRegistries.ENTITY_TYPE.getId(EntityType.ITEM_FRAME), BuiltInRegistries.ITEM.getId(Items.ITEM_FRAME)),
            List.of(BuiltInRegistries.ENTITY_TYPE.getId(EntityType.GLOW_ITEM_FRAME), BuiltInRegistries.ITEM.getId(Items.GLOW_ITEM_FRAME))));
        values.put("metadata", List.of(item.id(), EntityDataSerializers.getSerializedId(item.serializer()),
            rotation.id(), EntityDataSerializers.getSerializedId(rotation.serializer())));
        values.put("direction", List.of(direction.id(), EntityDataSerializers.getSerializedId(direction.serializer())));
        values.put("rotations", ItemFrame.NUM_ROTATIONS);
        values.put("state_count", count);
        values.put("support_sha256", HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(packed)));

        var registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var geometry = ItemFrame.class.getDeclaredMethod("createBoundingBox", BlockPos.class, Direction.class, boolean.class);
        geometry.setAccessible(true);
        var frames = new ArrayList<>();
        var angles = new ArrayList<>();
        var directions = new ArrayList<>();
        for (boolean glow : List.of(false, true)) {
            for (Direction face : Direction.values()) {
                var frame = glow ? new net.minecraft.world.entity.decoration.GlowItemFrame(level, POS, face)
                    : new ItemFrame(level, POS, face);
                frame.setId(91);
                frame.setUUID(UUID_VALUE);
                var empty = (AABB)geometry.invoke(frame, POS, face, false);
                var map = (AABB)geometry.invoke(frame, POS, face, true);
                if (!glow) {
                    angles.add(List.of((int)frame.getYRot(), (int)frame.getXRot(), (int)frame.getYHeadRot()));
                    directions.add(List.of(bounds(empty.move(-POS.getX(),-POS.getY(),-POS.getZ())),
                        bounds(map.move(-POS.getX(),-POS.getY(),-POS.getZ()))));
                }
                frames.add(List.of(glow, face.get3DDataValue(), bounds(empty), bounds(map),
                    payload(frame.getAddEntityPacket(null), registry)));
            }
        }
        values.put("offsets", directions);
        values.put("angles", angles);
        Files.writeString(out.resolve("item_frames.json"), new Gson().toJson(values) + "\n");

        var fixture = new LinkedHashMap<String,Object>();
        fixture.put("frames", frames);
        var probe = (ProbeFrame)unsafe.allocateInstance(ProbeFrame.class);
        var rotations = new ArrayList<>();
        for (ItemStack held : List.of(ItemStack.EMPTY, new ItemStack(Items.DIAMOND))) {
            probe.testItem = held;
            for (int rot = 0; rot < ItemFrame.NUM_ROTATIONS; rot++) {
                probe.testRotation = rot;
                var packet = new ClientboundSetEntityDataPacket(91, List.of(
                    SynchedEntityData.DataValue.create(direction, Direction.EAST),
                    SynchedEntityData.DataValue.create(item, held), SynchedEntityData.DataValue.create(rotation, rot)));
                rotations.add(List.of(held.isEmpty() ? 0 : BuiltInRegistries.ITEM.getId(held.getItem()), rot,
                    probe.getAnalogOutput(), payload(packet, registry)));
            }
        }
        fixture.put("rotations", rotations);
        Files.writeString(out.resolve("item-frames-native.json"), new Gson().toJson(fixture) + "\n");
    }
}
