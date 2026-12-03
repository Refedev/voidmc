/* Export sign payloads and complete packets with the installed Java 26.1 codecs. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.function.Consumer;
import net.minecraft.ChatFormatting;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.chat.Component;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.game.*;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.item.DyeColor;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.entity.*;
import net.minecraft.world.level.block.state.BlockState;

public final class ExportSigns {
    private final RegistryAccess access = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
    private final BlockPos first = new BlockPos(-17, -32, 34);
    private final BlockPos second = new BlockPos(-32, 80, 47);
    private final World world;
    private final List<Object> chunkEntries = new ArrayList<>();
    private final Map<String, Object> samples = new LinkedHashMap<>();

    // The native block entity needs registry access to form both packets. Suppress
    // its world notifications so the fixture can run without a server or save.
    private static final class World extends ServerLevel {
        RegistryAccess access;
        private World() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public RegistryAccess registryAccess() { return access; }
        @Override public void blockEntityChanged(BlockPos pos) {}
        @Override public void updateNeighbourForOutputSignal(BlockPos pos, Block block) {}
        @Override public void sendBlockUpdated(BlockPos pos, BlockState old, BlockState state, int flags) {}
    }

    private ExportSigns() throws Exception {
        Field field = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        field.setAccessible(true);
        world = (World) ((sun.misc.Unsafe) field.get(null)).allocateInstance(World.class);
        world.access = access;
    }

    private String wire(Consumer<RegistryFriendlyByteBuf> encode) {
        var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(), access);
        try {
            encode.accept(buffer);
            return ByteBufUtil.hexDump(buffer);
        } finally {
            buffer.release();
        }
    }

    private static List<Integer> coordinates(BlockPos pos) {
        return List.of(pos.getX(), pos.getY(), pos.getZ());
    }

    private static Object chunkEntry(SignBlockEntity sign) throws Exception {
        var type = Class.forName("net.minecraft.network.protocol.game.ClientboundLevelChunkPacketData$BlockEntityInfo");
        var factory = type.getDeclaredMethod("create", BlockEntity.class);
        factory.setAccessible(true);
        return factory.invoke(null, sign);
    }

    @SuppressWarnings("unchecked")
    private static StreamCodec<RegistryFriendlyByteBuf, Object> chunkCodec(String name) throws Exception {
        var type = Class.forName("net.minecraft.network.protocol.game.ClientboundLevelChunkPacketData$BlockEntityInfo");
        var codec = type.getDeclaredField(name);
        codec.setAccessible(true);
        return (StreamCodec<RegistryFriendlyByteBuf, Object>) codec.get(null);
    }

    private void record(String name, SignBlockEntity sign, boolean includeInChunk) throws Exception {
        var tag = sign.getUpdateTag(access);
        var packet = sign.getUpdatePacket();
        if (!tag.equals(packet.getTag())) throw new AssertionError("live tag differs from native update tag");
        var entry = chunkEntry(sign);
        if (includeInChunk) chunkEntries.add(entry);
        var info = new LinkedHashMap<String, Object>();
        info.put("position", coordinates(sign.getBlockPos()));
        info.put("type", BuiltInRegistries.BLOCK_ENTITY_TYPE.getId(sign.getType()));
        info.put("waxed", sign.isWaxed());
        for (boolean front : List.of(true, false)) {
            var side = sign.getText(front);
            var face = new LinkedHashMap<String, Object>();
            face.put("lines", Arrays.stream(side.getMessages(false)).map(Component::getString).toList());
            face.put("filtered_lines", Arrays.stream(side.getMessages(true)).map(Component::getString).toList());
            face.put("color", side.getColor().getName());
            face.put("glowing", side.hasGlowingText());
            info.put(front ? "front" : "back", face);
        }
        var rowCodec = chunkCodec("STREAM_CODEC");
        var clientbound = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(access)).codec();
        info.put("nbt_snbt", tag.toString());
        info.put("nbt_hex", wire(buf -> buf.writeNbt(tag)));
        info.put("block_entity_body_hex", wire(buf -> ClientboundBlockEntityDataPacket.STREAM_CODEC.encode(buf, packet)));
        info.put("block_entity_packet_hex", wire(buf -> clientbound.encode(buf, packet)));
        info.put("chunk_row_hex", wire(buf -> rowCodec.encode(buf, entry)));
        samples.put(name, info);
    }

    private boolean accepts(String line) {
        var packet = new ServerboundSignUpdatePacket(first, true, line, "", "", "");
        var buf = new RegistryFriendlyByteBuf(Unpooled.buffer(), access);
        try {
            ServerboundSignUpdatePacket.STREAM_CODEC.encode(buf, packet);
            var decoded = ServerboundSignUpdatePacket.STREAM_CODEC.decode(buf);
            return buf.readableBytes() == 0 && decoded.getLines()[0].equals(line);
        } catch (io.netty.handler.codec.DecoderException expected) {
            return false;
        } finally {
            buf.release();
        }
    }

    private void write(Path path) throws Exception {
        var data = new LinkedHashMap<String, Object>();
        var types = new LinkedHashMap<String, Object>();
        for (var type : List.of(BlockEntityType.SIGN, BlockEntityType.HANGING_SIGN)) {
            types.put(BuiltInRegistries.BLOCK_ENTITY_TYPE.getKey(type).getPath(), BuiltInRegistries.BLOCK_ENTITY_TYPE.getId(type));
        }
        data.put("block_entity_types", types);
        var clientbound = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(access)).codec();
        var serverbound = GameProtocols.SERVERBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(access), () -> false).codec();
        var lines = List.of("Ho\u015f geldin", "N\0UL", "\ud83d\ude80", "");
        data.put("position", coordinates(first));
        data.put("update_lines", lines);
        for (boolean front : List.of(true, false)) {
            String side = front ? "front" : "back";
            var open = new ClientboundOpenSignEditorPacket(first, front);
            var update = new ServerboundSignUpdatePacket(first, front, lines.get(0), lines.get(1), lines.get(2), lines.get(3));
            data.put("open_" + side + "_body_hex", wire(buf -> ClientboundOpenSignEditorPacket.STREAM_CODEC.encode(buf, open)));
            data.put("open_" + side + "_packet_hex", wire(buf -> clientbound.encode(buf, open)));
            data.put("update_" + side + "_body_hex", wire(buf -> ServerboundSignUpdatePacket.STREAM_CODEC.encode(buf, update)));
            data.put("update_" + side + "_packet_hex", wire(buf -> serverbound.encode(buf, update)));
        }

        var limit = ServerboundSignUpdatePacket.class.getDeclaredField("MAX_STRING_LENGTH");
        limit.setAccessible(true);
        data.put("line_limit_utf16", limit.getInt(null));
        var limits = new LinkedHashMap<String, Boolean>();
        for (int n : List.of(384, 385)) {
            limits.put("ascii_" + n, accepts("A".repeat(n)));
            limits.put("bmp_" + n, accepts("\u754C".repeat(n)));
        }
        for (int n : List.of(192, 193)) limits.put("emoji_" + n, accepts("\ud83d\ude80".repeat(n)));
        data.put("decoder_accepts", limits);
        var formatting = new LinkedHashMap<String, String>();
        for (var line : List.of("a\u00a7cb\u00a7Rc", "\u00a7x1\u00a7g", "\u00a7z", "N\0UL", "a\nb")) {
            formatting.put(line, ChatFormatting.stripFormatting(line));
        }
        data.put("stripped_formatting", formatting);

        var sign = new SignBlockEntity(first, Blocks.OAK_SIGN.defaultBlockState());
        sign.setLevel(world);
        record("blank", sign, false);
        var front = sign.getFrontText();
        for (int i = 0; i < lines.size(); i++) front = front.setMessage(i, Component.literal(lines.get(i)));
        sign.setText(front, true);
        sign.setText(sign.getBackText().setMessage(1, Component.literal("arka")), false);
        record("two_sided", sign, true);

        var hanging = new HangingSignBlockEntity(second, Blocks.OAK_WALL_HANGING_SIGN.defaultBlockState());
        hanging.setLevel(world);
        record("blank_hanging", hanging, false);
        hanging.setText(hanging.getBackText().setMessage(0, Component.literal("Merhaba"))
            .setColor(DyeColor.CYAN).setHasGlowingText(true), false);
        hanging.setWaxed(true);
        record("styled_hanging", hanging, true);
        sign.setText(sign.getFrontText().setMessage(0, Component.literal("raw"), Component.literal("filtered")), true);
        record("filtered", sign, false);

        data.put("samples", samples);
        var listCodec = chunkCodec("LIST_STREAM_CODEC");
        data.put("chunk_list_hex", wire(buf -> listCodec.encode(buf, chunkEntries)));
        Files.writeString(path.resolve("native-signs.json"), new Gson().toJson(data));
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        new ExportSigns().write(Path.of(args[0]));
    }
}
