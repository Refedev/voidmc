/* Emit complete 26.1 clientbound frames, including the registered packet ID. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Optional;
import java.util.UUID;
import net.minecraft.SharedConstants;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.Vec3i;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.game.ClientboundTrackedWaypointPacket;
import net.minecraft.network.protocol.game.GameProtocols;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.level.ChunkPos;
import net.minecraft.world.waypoints.Waypoint;
import static net.minecraft.network.protocol.game.ClientboundTrackedWaypointPacket.*;

public final class ExportWaypoints {
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var codec = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        var id = UUID.fromString("00112233-4455-6677-8899-aabbccddeeff");
        var icon = new Waypoint.Icon();
        var colored = new Waypoint.Icon();
        colored.color = Optional.of(0x123456);
        var packets = new LinkedHashMap<String, ClientboundTrackedWaypointPacket>();
        packets.put("block", addWaypointPosition(id, icon, new Vec3i(-257, -45, 987654)));
        packets.put("move", updateWaypointPosition(id, colored, new Vec3i(123, 100, -33)));
        packets.put("chunk", addWaypointChunk(id, icon, new ChunkPos(-17, 333)));
        packets.put("shift", updateWaypointChunk(id, colored, new ChunkPos(222, -3)));
        packets.put("angle", addWaypointAzimuth(id, icon, -1.25f));
        packets.put("turn", updateWaypointAzimuth(id, colored, 0.5f));
        packets.put("remove", removeWaypoint(id));
        var frames = new LinkedHashMap<String, String>();
        for (var entry : packets.entrySet()) {
            var buf = new RegistryFriendlyByteBuf(Unpooled.buffer(), registry);
            try {
                codec.encode(buf, entry.getValue());
                frames.put(entry.getKey(), ByteBufUtil.hexDump(buf));
            } finally {
                buf.release();
            }
        }
        var lookup = net.minecraft.data.registries.VanillaRegistries.createLookup();
        for (var pending : BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup)) pending.apply();
        var masks = new LinkedHashMap<String, Integer>();
        for (var item : BuiltInRegistries.ITEM) {
            item.getDefaultInstance().forEachModifier(net.minecraft.world.entity.EquipmentSlot.HEAD, (attr, mod) -> {
                if (attr.equals(net.minecraft.world.entity.ai.attributes.Attributes.WAYPOINT_TRANSMIT_RANGE)
                    && mod.amount() == -1.0 && mod.operation().name().equals("ADD_MULTIPLIED_TOTAL")) {
                    masks.put(BuiltInRegistries.ITEM.getKey(item).getPath(), BuiltInRegistries.ITEM.getId(item));
                }
            });
        }
        Files.writeString(Path.of(args[0]).resolve("native-masks.json"), new Gson().toJson(masks));
        Files.writeString(Path.of(args[0]).resolve("native-waypoints.json"), new Gson().toJson(frames));
    }
}
