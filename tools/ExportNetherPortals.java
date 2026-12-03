/* Probe Java 26.1 portal geometry, charging and the native Respawn codec. */
import com.google.gson.Gson;
import com.mojang.serialization.Lifecycle;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.*;
import net.minecraft.core.registries.Registries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.game.*;
import net.minecraft.resources.Identifier;
import net.minecraft.resources.ResourceKey;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.PortalProcessor;
import net.minecraft.world.level.BlockGetter;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.dimension.DimensionType;
import net.minecraft.world.level.material.FluidState;
import net.minecraft.world.level.portal.PortalShape;
import net.minecraft.world.level.portal.TeleportTransition;

public final class ExportNetherPortals {
    private static final class World implements BlockGetter {
        final Map<BlockPos,BlockState> blocks = new HashMap<>();
        @Override public int getMinY() { return -64; }
        @Override public int getHeight() { return 384; }
        @Override public BlockState getBlockState(BlockPos pos) { return blocks.getOrDefault(pos, Blocks.AIR.defaultBlockState()); }
        @Override public FluidState getFluidState(BlockPos pos) { return getBlockState(pos).getFluidState(); }
        @Override public BlockEntity getBlockEntity(BlockPos pos) { return null; }
    }

    private static boolean valid(Direction.Axis axis, int width, int height) {
        var world = new World();
        var step = axis == Direction.Axis.X ? Direction.EAST : Direction.SOUTH;
        var origin = new BlockPos(-4, 60, -17);
        var obsidian = Blocks.OBSIDIAN.defaultBlockState();
        for (int i=0; i<width; i++) {
            world.blocks.put(origin.relative(step, i).below(), obsidian);
            world.blocks.put(origin.relative(step, i).above(height), obsidian);
        }
        for (int j=0; j<height; j++) {
            world.blocks.put(origin.above(j).relative(step.getOpposite()), obsidian);
            world.blocks.put(origin.above(j).relative(step, width), obsidian);
        }
        return PortalShape.findAnyShape(world, origin, axis).isValid();
    }

    private static List<Integer> charge(int delay) {
        Portal portal = new Portal() {
            @Override public int getPortalTransitionTime(ServerLevel world, Entity entity) { return delay; }
            @Override public TeleportTransition getPortalDestination(ServerLevel world, Entity entity, BlockPos pos) { return null; }
        };
        var processor = new PortalProcessor(portal, BlockPos.ZERO);
        int ticks = 1;
        while (!processor.processPortalTeleportation(null, null, true)) {
            processor.setAsInsidePortalThisTick(true);
            ticks++;
        }
        processor.processPortalTeleportation(null, null, true);
        return List.of(ticks, processor.getPortalTime());
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var lookup = VanillaRegistries.createLookup().lookupOrThrow(Registries.DIMENSION_TYPE);
        var dimensions = new MappedRegistry<DimensionType>(Registries.DIMENSION_TYPE, Lifecycle.stable());
        lookup.listElements().sorted(Comparator.comparing(holder -> holder.key().identifier().toString()))
              .forEach(holder -> dimensions.register(holder.key(), holder.value(), RegistrationInfo.BUILT_IN));
        var access = new RegistryAccess.ImmutableRegistryAccess(List.of(dimensions.freeze()));
        var nether = dimensions.getOrThrow(ResourceKey.create(Registries.DIMENSION_TYPE, Identifier.withDefaultNamespace("the_nether")));
        var overworld = dimensions.getOrThrow(ResourceKey.create(Registries.DIMENSION_TYPE, Identifier.withDefaultNamespace("overworld")));
        var packet = new ClientboundRespawnPacket(new CommonPlayerSpawnInfo(nether, Level.NETHER, 0L, GameType.SURVIVAL,
            GameType.SURVIVAL, false, true, Optional.of(GlobalPos.of(Level.OVERWORLD, new BlockPos(3, 64, 5))), 10, 63),
            ClientboundRespawnPacket.KEEP_ALL_DATA);
        var codec = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(access)).codec();
        var wire = new RegistryFriendlyByteBuf(Unpooled.buffer(), access);
        codec.encode(wire, packet);
        String wireHex = ByteBufUtil.hexDump(wire);
        if (!codec.decode(wire).equals(packet) || wire.readableBytes() != 0) throw new AssertionError("Respawn codec did not round trip");
        wire.release();

        var result = new LinkedHashMap<String,Object>();
        result.put("respawn", wireHex);
        result.put("scale", List.of(DimensionType.getTeleportationScale(overworld.value(),nether.value()),
                                    DimensionType.getTeleportationScale(nether.value(),overworld.value())));
        result.put("states", List.of(Block.getId(Blocks.NETHER_PORTAL.defaultBlockState().setValue(NetherPortalBlock.AXIS, Direction.Axis.X)),
                                     Block.getId(Blocks.NETHER_PORTAL.defaultBlockState().setValue(NetherPortalBlock.AXIS, Direction.Axis.Z))));
        result.put("frames", List.of(valid(Direction.Axis.X, 2, 3), valid(Direction.Axis.Z, 21, 21),
            valid(Direction.Axis.X, 1, 3), valid(Direction.Axis.X, 2, 2), valid(Direction.Axis.Z, 22, 3), valid(Direction.Axis.Z, 2, 22)));
        result.put("charge", List.of(charge(0), charge(80)));
        Files.writeString(Path.of(args[0]).resolve("nether-portals-native.json"), new Gson().toJson(result) + "\n");
    }
}
