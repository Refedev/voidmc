/* Native 26.1 codecs for an original two-node advancement tree. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.*;
import java.util.function.Consumer;
import net.minecraft.SharedConstants;
import net.minecraft.advancements.*;
import net.minecraft.core.ClientAsset;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.chat.Component;
import net.minecraft.network.protocol.game.ClientboundSelectAdvancementsTabPacket;
import net.minecraft.network.protocol.game.ClientboundUpdateAdvancementsPacket;
import net.minecraft.network.protocol.game.ServerboundSeenAdvancementsPacket;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.item.ItemStackTemplate;
import net.minecraft.world.item.Items;

public class ExportAdvancements {
    private static String wire(RegistryAccess access, Consumer<RegistryFriendlyByteBuf> encoder) {
        var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(), access);
        try {
            encoder.accept(buffer);
            return ByteBufUtil.hexDump(buffer);
        } finally {
            buffer.release();
        }
    }

    private static AdvancementHolder holder(String name, Identifier parent, DisplayInfo display,
                                            AdvancementRequirements requirements) {
        var definition = new Advancement(Optional.ofNullable(parent), Optional.ofNullable(display),
            AdvancementRewards.EMPTY, Map.of(), requirements, false);
        return new AdvancementHolder(Identifier.parse(name), definition);
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var access = new RegistryAccess.ImmutableRegistryAccess(List.of(BuiltInRegistries.ITEM,
            BuiltInRegistries.DATA_COMPONENT_TYPE));
        String texture = "minecraft:gui/advancements/backgrounds/husbandry";
        var background = new ClientAsset.ResourceTexture(Identifier.parse(texture));
        var rootDisplay = new DisplayInfo(new ItemStackTemplate(Items.PAPER, 2),
            Component.literal("Field Notes"), Component.literal("Record your visits."),
            Optional.of(background), AdvancementType.TASK, false, false, false);
        var root = holder("voidmc:field_log", null, rootDisplay, AdvancementRequirements.allOf(List.of("joined")));
        var leafDisplay = new DisplayInfo(new ItemStackTemplate(Items.WHEAT_SEEDS),
            Component.literal("First Bed"), Component.literal("Plant and tend a crop."),
            Optional.empty(), AdvancementType.GOAL, true, true, true);
        leafDisplay.setLocation(1.25f, -.5f);
        var requirements = new AdvancementRequirements(List.of(List.of("planted"), List.of("watered", "found")));
        var leaf = holder("voidmc:field_log/first_crop", root.id(), leafDisplay, requirements);
        var headless = holder("voidmc:field_log/hidden_record", leaf.id(), null,
            AdvancementRequirements.anyOf(List.of("check_a", "check_b")));

        long first = 1688123456789L, second = first + 98765;
        var progressConstructor = AdvancementProgress.class.getDeclaredConstructor(Map.class);
        progressConstructor.setAccessible(true);
        var initial = new LinkedHashMap<String, CriterionProgress>();
        initial.put("planted", new CriterionProgress(Instant.ofEpochMilli(first)));
        initial.put("watered", new CriterionProgress());
        initial.put("found", new CriterionProgress());
        var started = progressConstructor.newInstance(initial);
        started.update(requirements);
        var done = new LinkedHashMap<String, CriterionProgress>(initial);
        done.put("found", new CriterionProgress(Instant.ofEpochMilli(second)));
        var completed = progressConstructor.newInstance(done);
        completed.update(requirements);
        if (started.isDone() || !completed.isDone()) throw new IllegalStateException("requirements");

        var data = new LinkedHashMap<String, Object>();
        data.put("types", Arrays.stream(AdvancementType.values()).map(Enum::name).toList());
        data.put("items", List.of(BuiltInRegistries.ITEM.getId(Items.PAPER),
            BuiltInRegistries.ITEM.getId(Items.WHEAT_SEEDS)));
        data.put("instants", List.of(first, second));
        data.put("background", background.id().toString());
        data.put("tree", wire(access, buffer -> ClientboundUpdateAdvancementsPacket.STREAM_CODEC.encode(
            buffer, new ClientboundUpdateAdvancementsPacket(true, List.of(root, leaf, headless),
                Set.of(), Map.of(leaf.id(), started), false))));
        data.put("grant", wire(access, buffer -> ClientboundUpdateAdvancementsPacket.STREAM_CODEC.encode(
            buffer, new ClientboundUpdateAdvancementsPacket(false, List.of(), Set.of(),
                Map.of(leaf.id(), completed), true))));
        data.put("remove", wire(access, buffer -> ClientboundUpdateAdvancementsPacket.STREAM_CODEC.encode(
            buffer, new ClientboundUpdateAdvancementsPacket(false, List.of(), Set.of(leaf.id()), Map.of(), false))));
        data.put("reset", wire(access, buffer -> ClientboundUpdateAdvancementsPacket.STREAM_CODEC.encode(
            buffer, new ClientboundUpdateAdvancementsPacket(true, List.of(), Set.of(), Map.of(), false))));
        data.put("select", wire(access, buffer -> ClientboundSelectAdvancementsTabPacket.STREAM_CODEC.encode(
            buffer, new ClientboundSelectAdvancementsTabPacket(root.id()))));
        data.put("clear_tab", wire(access, buffer -> ClientboundSelectAdvancementsTabPacket.STREAM_CODEC.encode(
            buffer, new ClientboundSelectAdvancementsTabPacket((Identifier) null))));
        data.put("opened", wire(access, buffer -> ServerboundSeenAdvancementsPacket.STREAM_CODEC.encode(
            buffer, ServerboundSeenAdvancementsPacket.openedTab(root))));
        data.put("closed", wire(access, buffer -> ServerboundSeenAdvancementsPacket.STREAM_CODEC.encode(
            buffer, ServerboundSeenAdvancementsPacket.closedScreen())));
        Files.writeString(Path.of(args[0], "native-advancements.json"), new Gson().toJson(data));
    }
}
