/* Export live weather steps from the Java 26.1 server implementation. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import net.minecraft.SharedConstants;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.Packet;
import net.minecraft.network.protocol.game.ClientboundGameEventPacket;
import net.minecraft.network.protocol.game.GameProtocols;
import net.minecraft.resources.ResourceKey;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.dedicated.DedicatedPlayerList;
import net.minecraft.server.dedicated.DedicatedServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.util.valueproviders.IntProvider;
import net.minecraft.world.flag.FeatureFlags;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.gamerules.GameRules;
import net.minecraft.world.level.saveddata.WeatherData;

public final class ExportWeather {
    private static RegistryAccess registry;

    private static final class World extends ServerLevel {
        GameRules rules;
        WeatherData weather;
        World() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public GameRules getGameRules() { return rules; }
        @Override public WeatherData getWeatherData() { return weather; }
        @Override public boolean canHaveWeather() { return true; }
        @Override public ResourceKey<Level> dimension() { return Level.OVERWORLD; }
    }

    private static final class Capture extends DedicatedPlayerList {
        List<String> frames;
        Capture() { super(null, null, null); }
        @Override public void broadcastAll(Packet<?> packet) { record(packet); }
        @Override public void broadcastAll(Packet<?> packet, ResourceKey<Level> dimension) { record(packet); }
        private void record(Packet<?> packet) {
            if (packet instanceof ClientboundGameEventPacket event) frames.add(wire(event));
        }
    }

    private static Field field(Class<?> owner, String name) throws Exception {
        var field = owner.getDeclaredField(name);
        field.setAccessible(true);
        return field;
    }

    private static String wire(ClientboundGameEventPacket event) {
        var protocol = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        var buf = new RegistryFriendlyByteBuf(Unpooled.buffer(), registry);
        try {
            protocol.encode(buf, event);
            return ByteBufUtil.hexDump(buf);
        } finally {
            buf.release();
        }
    }

    private static List<Object> ramp(World world, Capture capture, boolean rain, boolean thunder) throws Exception {
        var step = ServerLevel.class.getDeclaredMethod("advanceWeatherCycle");
        step.setAccessible(true);
        world.weather.setRainTime(10000);
        world.weather.setThunderTime(10000);
        world.weather.setRaining(rain);
        world.weather.setThundering(thunder);
        var rows = new ArrayList<Object>();
        for (int tick = 0; tick <= 102; tick++) {
            capture.frames.clear();
            if (tick > 0) step.invoke(world);
            rows.add(List.of(
                Float.floatToIntBits(world.getRainLevel(1F)),
                Float.floatToIntBits(field(Level.class, "thunderLevel").getFloat(world)),
                world.isRaining(), world.isThundering(), List.copyOf(capture.frames)));
        }
        return rows;
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var unsafe = (sun.misc.Unsafe) field(sun.misc.Unsafe.class, "theUnsafe").get(null);
        var world = (World) unsafe.allocateInstance(World.class);
        var server = (MinecraftServer) unsafe.allocateInstance(DedicatedServer.class);
        var capture = (Capture) unsafe.allocateInstance(Capture.class);
        capture.frames = new ArrayList<>();
        server.setPlayerList(capture);
        field(ServerLevel.class, "server").set(world, server);
        world.weather = new WeatherData();
        world.rules = new GameRules(FeatureFlags.VANILLA_SET);
        var data = new LinkedHashMap<String, Object>();
        var ranges = new LinkedHashMap<String, Object>();
        for (var name : List.of("RAIN_DELAY", "RAIN_DURATION", "THUNDER_DELAY", "THUNDER_DURATION")) {
            var provider = (IntProvider) field(ServerLevel.class, name).get(null);
            ranges.put(name, List.of(provider.minInclusive(), provider.maxInclusive()));
        }
        data.put("ranges", ranges);
        data.put("commands", Map.of(
            "start", wire(new ClientboundGameEventPacket(ClientboundGameEventPacket.START_RAINING, 0F)),
            "stop", wire(new ClientboundGameEventPacket(ClientboundGameEventPacket.STOP_RAINING, 0F)),
            "rain", wire(new ClientboundGameEventPacket(ClientboundGameEventPacket.RAIN_LEVEL_CHANGE, .25F)),
            "thunder", wire(new ClientboundGameEventPacket(ClientboundGameEventPacket.THUNDER_LEVEL_CHANGE, .75F))));
        data.put("up", ramp(world, capture, true, true));
        data.put("down", ramp(world, capture, false, false));
        data.put("dry_thunder", ramp(world, capture, false, true));
        Files.writeString(Path.of(args[0]).resolve("native-weather.json"), new Gson().toJson(data));
    }
}
