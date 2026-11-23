/* Inspect the exact 26.1 registry ID spaces and request/response codecs. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import it.unimi.dsi.fastutil.objects.Object2IntLinkedOpenHashMap;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.function.Consumer;
import net.minecraft.SharedConstants;
import net.minecraft.core.Registry;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.game.ClientboundAwardStatsPacket;
import net.minecraft.network.protocol.game.ServerboundClientCommandPacket;
import net.minecraft.server.Bootstrap;
import net.minecraft.stats.Stat;
import net.minecraft.stats.StatType;
import net.minecraft.stats.Stats;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;

public class ExportStatistics {
    private static <T> List<String> names(Registry<T> registry) {
        var names = new String[registry.size()];
        for (var value : registry) names[registry.getId(value)] = registry.getKey(value).toString();
        return List.of(names);
    }

    private static String wire(RegistryAccess access, Consumer<RegistryFriendlyByteBuf> encode) {
        var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(), access);
        try {
            encode.accept(buffer);
            return ByteBufUtil.hexDump(buffer);
        } finally {
            buffer.release();
        }
    }

    private static <T> void sample(Object2IntLinkedOpenHashMap<Stat<?>> entries, List<int[]> rows,
                                   StatType<T> type, Registry<T> registry, T value, int count) {
        entries.put(type.get(value), count);
        rows.add(new int[] { BuiltInRegistries.STAT_TYPE.getId(type), registry.getId(value), count });
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var directory = Path.of(args[0]);
        var access = new RegistryAccess.ImmutableRegistryAccess(List.of(BuiltInRegistries.STAT_TYPE,
            BuiltInRegistries.CUSTOM_STAT, BuiltInRegistries.BLOCK, BuiltInRegistries.ITEM, BuiltInRegistries.ENTITY_TYPE));
        var data = new LinkedHashMap<String,Object>();
        data.put("types", names(BuiltInRegistries.STAT_TYPE));
        data.put("blocks", names(BuiltInRegistries.BLOCK));
        data.put("items", names(BuiltInRegistries.ITEM));
        data.put("entities", names(BuiltInRegistries.ENTITY_TYPE));
        data.put("custom", names(BuiltInRegistries.CUSTOM_STAT));
        int stateCount = Block.BLOCK_STATE_REGISTRY.size();
        var blocks = ByteBuffer.allocate(stateCount * 2).order(ByteOrder.LITTLE_ENDIAN);
        for (int state = 0; state < stateCount; state++) {
            blocks.putShort((short) BuiltInRegistries.BLOCK.getId(Block.stateById(state).getBlock()));
        }
        Files.write(directory.resolve("native-statistic-state-blocks.bin"), blocks.array());
        var request = ServerboundClientCommandPacket.Action.REQUEST_STATS;
        data.put("request", request.ordinal());
        data.put("request_hex", wire(access, buffer -> ServerboundClientCommandPacket.STREAM_CODEC.encode(
            buffer, new ServerboundClientCommandPacket(request))));
        var entries = new Object2IntLinkedOpenHashMap<Stat<?>>();
        var rows = new ArrayList<int[]>();
        sample(entries, rows, Stats.BLOCK_MINED, BuiltInRegistries.BLOCK, Blocks.STONE, 2);
        sample(entries, rows, Stats.ITEM_CRAFTED, BuiltInRegistries.ITEM, Items.GLASS_BOTTLE, 20);
        sample(entries, rows, Stats.ENTITY_KILLED, BuiltInRegistries.ENTITY_TYPE, EntityType.ZOMBIE, 127);
        sample(entries, rows, Stats.CUSTOM, BuiltInRegistries.CUSTOM_STAT, Stats.DEATHS, 128);
        sample(entries, rows, Stats.CUSTOM, BuiltInRegistries.CUSTOM_STAT, Stats.PLAY_TIME, Integer.MAX_VALUE);
        data.put("sample_rows", rows);
        data.put("sample_hex", wire(access, buffer -> ClientboundAwardStatsPacket.STREAM_CODEC.encode(
            buffer, new ClientboundAwardStatsPacket(entries))));
        data.put("empty_hex", wire(access, buffer -> ClientboundAwardStatsPacket.STREAM_CODEC.encode(
            buffer, new ClientboundAwardStatsPacket(new Object2IntLinkedOpenHashMap<>()))));
        Files.writeString(directory.resolve("native-statistics.json"), new Gson().toJson(data));
    }
}
