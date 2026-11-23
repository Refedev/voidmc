import com.mojang.serialization.Lifecycle;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import net.minecraft.SharedConstants;
import net.minecraft.core.MappedRegistry;
import net.minecraft.core.RegistrationInfo;
import net.minecraft.core.Registry;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.core.registries.Registries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.game.ClientboundChunksBiomesPacket;
import net.minecraft.network.protocol.game.ClientboundChunksBiomesPacket.ChunkBiomeData;
import net.minecraft.network.protocol.game.GameProtocols;
import net.minecraft.resources.Identifier;
import net.minecraft.resources.ResourceKey;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.level.ChunkPos;
import net.minecraft.world.level.biome.Biome;
import net.minecraft.world.level.chunk.PalettedContainerFactory;

public final class ExportChunkBiomes {
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var generated = VanillaRegistries.createLookup().lookupOrThrow(Registries.BIOME);
        var biomes = new MappedRegistry<Biome>(Registries.BIOME, Lifecycle.stable());
        generated.listElements().sorted(Comparator.comparing(holder -> holder.key().identifier().toString()))
                 .forEach(holder -> biomes.register(holder.key(), holder.value(), RegistrationInfo.BUILT_IN));
        List<Registry<?>> registries = new ArrayList<>();
        RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY).registries()
                      .forEach(entry -> registries.add(entry.value()));
        registries.add(biomes.freeze());
        var access = new RegistryAccess.ImmutableRegistryAccess(registries);
        var factories = PalettedContainerFactory.create(access);
        var mixed = factories.createForBiomes();
        var savanna = biomes.getOrThrow(ResourceKey.create(Registries.BIOME, Identifier.withDefaultNamespace("savanna")));
        var taiga = biomes.getOrThrow(ResourceKey.create(Registries.BIOME, Identifier.withDefaultNamespace("taiga")));
        mixed.set(0, 0, 0, savanna);
        mixed.set(3, 3, 3, taiga);
        var single = factories.createForBiomes();
        var plains = biomes.getOrThrow(ResourceKey.create(Registries.BIOME, Identifier.withDefaultNamespace("plains")));
        var direct = factories.createForBiomes();
        var chosen = biomes.listElements().filter(holder -> holder != plains).limit(9).toList();
        var directIds = new StringBuilder();
        for (int index = 0; index < chosen.size(); index++) {
            var holder = chosen.get(index);
            direct.set(index % 4, 0, index / 4, holder);
            directIds.append(' ').append(biomes.getId(holder.value()));
        }
        var inside = new RegistryFriendlyByteBuf(Unpooled.buffer(), access);
        single.write(inside);
        mixed.write(inside);
        direct.write(inside);
        var code = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(access)).codec();
        var wire = new RegistryFriendlyByteBuf(Unpooled.buffer(), access);
        var rows = List.of(new ChunkBiomeData(new ChunkPos(-3, 8), ByteBufUtil.getBytes(inside)),
                           new ChunkBiomeData(new ChunkPos(9, -16), new byte[]{0, 0}));
        code.encode(wire, new ClientboundChunksBiomesPacket(rows));
        var hex = ByteBufUtil.hexDump(wire);
        var decoded = (ClientboundChunksBiomesPacket) code.decode(wire);
        for (int index = 0; index < rows.size(); index++) {
            var expected = rows.get(index);
            var actual = decoded.chunkBiomeData().get(index);
            if (!expected.pos().equals(actual.pos()) || !java.util.Arrays.equals(expected.buffer(), actual.buffer())) {
                throw new AssertionError("biome packet did not round trip");
            }
        }
        if (wire.readableBytes() != 0) throw new AssertionError("biome packet contains trailing data");
        Files.writeString(Path.of(args[0]).resolve("native-chunks-biomes.txt"),
            "wire " + hex + "\npalettes " + ByteBufUtil.hexDump(inside) + "\nplains "
                + biomes.getId(plains.value()) + "\nsavanna " + biomes.getId(savanna.value())
                + "\ntaiga " + biomes.getId(taiga.value()) + "\ndirect" + directIds + "\n");
        wire.release();
        inside.release();
    }
}
