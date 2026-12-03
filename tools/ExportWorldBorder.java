/* Run the installed Java 26.1 border and its play codecs for reproducible fixtures. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.Packet;
import net.minecraft.network.protocol.game.ClientGamePacketListener;
import net.minecraft.network.protocol.game.ClientboundInitializeBorderPacket;
import net.minecraft.network.protocol.game.ClientboundSetBorderCenterPacket;
import net.minecraft.network.protocol.game.ClientboundSetBorderLerpSizePacket;
import net.minecraft.network.protocol.game.ClientboundSetBorderSizePacket;
import net.minecraft.network.protocol.game.ClientboundSetBorderWarningDelayPacket;
import net.minecraft.network.protocol.game.ClientboundSetBorderWarningDistancePacket;
import net.minecraft.network.protocol.game.GameProtocols;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.level.border.WorldBorder;
import net.minecraft.world.phys.AABB;

public final class ExportWorldBorder {
    private final RegistryAccess registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
    private final Map<String, Object> frames = new LinkedHashMap<>();

    private void frame(String name, Packet<? super ClientGamePacketListener> packet) {
        var codec = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(), registry);
        try {
            codec.encode(buffer, packet);
            frames.put(name, ByteBufUtil.hexDump(buffer));
        } finally {
            buffer.release();
        }
    }

    private static List<Double> bounds(WorldBorder border) {
        return List.of(border.getMinX(), border.getMaxX(), border.getMinZ(), border.getMaxZ());
    }

    private void export(Path directory) throws Exception {
        var border = new WorldBorder();
        border.applyInitialSettings(0);
        frame("default", new ClientboundInitializeBorderPacket(border));
        var result = new LinkedHashMap<String, Object>();
        result.put("defaults", List.of(border.getSize(), border.getAbsoluteMaxSize(),
            border.getWarningBlocks(), border.getWarningTime(), border.getSafeZone(), border.getDamagePerBlock()));
        result.put("frames", frames);
        border.setCenter(3.25, -4.5);
        border.setSize(20.5);
        border.setWarningBlocks(7);
        border.setWarningTime(370);
        frame("static", new ClientboundInitializeBorderPacket(border));
        frame("center", new ClientboundSetBorderCenterPacket(border));
        frame("size", new ClientboundSetBorderSizePacket(border));
        frame("warning_delay", new ClientboundSetBorderWarningDelayPacket(border));
        frame("warning_reach", new ClientboundSetBorderWarningDistancePacket(border));
        result.put("bounds", bounds(border));
        var blocks = new ArrayList<>();
        for (int x : new int[] {-8, -7, 13, 14}) {
            for (int z : new int[] {-15, -14, 5, 6}) {
                blocks.add(List.of(x, z, border.isWithinBounds(new BlockPos(x, 64, z))));
            }
        }
        result.put("blocks", blocks);
        double halfWidth = EntityType.PLAYER.getDimensions().width() / 2.0;
        result.put("half_width", halfWidth);
        var box = new AABB(13.0 - halfWidth, 64, -4.5 - halfWidth, 13.0 + halfWidth, 65.8, -4.5 + halfWidth);
        result.put("collision_x", 13.0 + border.getCollisionShape().collide(Direction.Axis.X, box, 2.0));

        border.lerpSizeBetween(20.5, 4.5, 140, 1000);
        frame("lerp", new ClientboundSetBorderLerpSizePacket(border));
        var samples = new ArrayList<>();
        for (int tick = 0; tick <= 140; tick++) {
            if (tick == 0 || tick == 13 || tick == 70 || tick == 140) {
                samples.add(List.of(tick, border.getSize(), border.getLerpTarget(), border.getLerpTime(), bounds(border)));
                frame("tick_" + tick, new ClientboundInitializeBorderPacket(border));
            }
            border.tick();
        }
        result.put("samples", samples);
        border.lerpSizeBetween(4.5, 30, 4294967300L, 1140);
        frame("long_lerp", new ClientboundSetBorderLerpSizePacket(border));
        border.setCenter(29999982.0, -29999980.0);
        border.setSize(20.5);
        result.put("clamped_bounds", bounds(border));
        Files.writeString(directory.resolve("native-world-border.json"), new Gson().toJson(result));
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        new ExportWorldBorder().export(Path.of(args[0]));
    }
}
