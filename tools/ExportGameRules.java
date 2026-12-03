/* Java 26.1 registered gamerules and native editor packet samples. */
import com.google.gson.Gson;
import com.mojang.brigadier.arguments.IntegerArgumentType;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.function.Consumer;
import net.minecraft.SharedConstants;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.FriendlyByteBuf;
import net.minecraft.network.protocol.game.ClientboundGameRuleValuesPacket;
import net.minecraft.network.protocol.game.ServerboundClientCommandPacket;
import net.minecraft.network.protocol.game.ServerboundSetGameRulePacket;
import net.minecraft.resources.ResourceKey;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.flag.FeatureFlags;
import net.minecraft.world.level.gamerules.GameRule;
import net.minecraft.world.level.gamerules.GameRules;

public class ExportGameRules {
    private static String wire(Consumer<FriendlyByteBuf> encoder) {
        var buffer = new FriendlyByteBuf(Unpooled.buffer());
        try {
            encoder.accept(buffer);
            return ByteBufUtil.hexDump(buffer);
        } finally {
            buffer.release();
        }
    }

    private static ResourceKey<GameRule<?>> key(GameRule<?> rule) {
        return BuiltInRegistries.GAME_RULE.getResourceKey(rule).orElseThrow();
    }

    private static <T> Map<String, Object> describe(GameRule<T> rule, Set<GameRule<?>> available) {
        var row = new LinkedHashMap<String, Object>();
        row.put("name", key(rule).identifier().toString());
        row.put("type", rule.valueClass().getSimpleName());
        row.put("category", rule.category().id().toString());
        row.put("default", rule.defaultValue());
        row.put("serialized", rule.serialize(rule.defaultValue()));
        row.put("default_enabled", available.contains(rule));
        if (rule.argument() instanceof IntegerArgumentType limits) {
            row.put("range", List.of(limits.getMinimum(), limits.getMaximum()));
        }
        return row;
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var enabled = new HashSet<>(new GameRules(FeatureFlags.DEFAULT_FLAGS).availableRules().toList());
        var data = new LinkedHashMap<String, Object>();
        data.put("rules", BuiltInRegistries.GAME_RULE.stream().sorted(Comparator.comparingInt(
            BuiltInRegistries.GAME_RULE::getId)).map(rule -> describe(rule, enabled)).toList());
        var sample = new LinkedHashMap<ResourceKey<GameRule<?>>, String>();
        sample.put(key(GameRules.KEEP_INVENTORY), "true");
        sample.put(key(GameRules.RANDOM_TICK_SPEED), "16");
        var command = ServerboundClientCommandPacket.Action.REQUEST_GAMERULE_VALUES;
        data.put("request", command.ordinal());
        data.put("request_hex", wire(buffer -> ServerboundClientCommandPacket.STREAM_CODEC.encode(
            buffer, new ServerboundClientCommandPacket(command))));
        data.put("values_hex", wire(buffer -> ClientboundGameRuleValuesPacket.STREAM_CODEC.encode(
            buffer, new ClientboundGameRuleValuesPacket(sample))));
        data.put("update_hex", wire(buffer -> ServerboundSetGameRulePacket.STREAM_CODEC.encode(
            buffer, new ServerboundSetGameRulePacket(sample.entrySet().stream().map(entry ->
                new ServerboundSetGameRulePacket.Entry(entry.getKey(), entry.getValue())).toList()))));
        data.put("bool_parse", parse(GameRules.KEEP_INVENTORY, List.of(
            "true", "false", "TRUE", "\"true\"", "'false'", "True", " true", "true ", "0", "", "\"true\"x")));
        data.put("int_parse", parse(GameRules.RANDOM_TICK_SPEED, List.of(
            "3", "03", "-0", "+3", "3.0", "3e0", "0x3", " 3", "3 ", "-1", "2147483647", "2147483648", "")));
        data.put("signed_parse", parse(GameRules.FIRE_SPREAD_RADIUS_AROUND_PLAYER, List.of(
            "-1", "-01", "0", "-2", "2147483647")));
        Files.writeString(Path.of(args[0], "native-gamerules.json"), new Gson().toJson(data));
    }

    private static <T> List<List<Object>> parse(GameRule<T> rule, List<String> values) {
        return values.stream().map(text -> Arrays.<Object>asList(
            text, rule.deserialize(text).result().orElse(null))).toList();
    }
}
