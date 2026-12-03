/* Record selected End portal behavior directly from the installed Java 26.1 JAR. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.lang.reflect.Proxy;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.*;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.game.*;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.LevelReader;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.entity.BlockEntityType;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.levelgen.feature.EndPlatformFeature;
import net.minecraft.world.level.ServerLevelAccessor;

public final class ExportEndPortals {
    private static BlockState frame(Direction face, boolean eye) {
        return Blocks.END_PORTAL_FRAME.defaultBlockState().setValue(EndPortalFrameBlock.FACING, face)
                     .setValue(EndPortalFrameBlock.HAS_EYE, eye);
    }

    private static List<Integer> pos(BlockPos p) {
        return List.of(p.getX(),p.getY(),p.getZ());
    }

    private static List<Object> pattern() {
        var blocks = new HashMap<BlockPos,BlockState>();
        var center = new BlockPos(15,64,-1);
        for (int i=-1; i<=1; i++) {
            blocks.put(center.offset(i,0,-2),frame(Direction.SOUTH,true));
            blocks.put(center.offset(i,0,2),frame(Direction.NORTH,true));
            blocks.put(center.offset(-2,0,i),frame(Direction.EAST,true));
            blocks.put(center.offset(2,0,i),frame(Direction.WEST,true));
        }
        var world = (LevelReader)Proxy.newProxyInstance(LevelReader.class.getClassLoader(),
            new Class<?>[]{LevelReader.class}, (object,method,args) -> switch (method.getName()) {
                case "getBlockState" -> blocks.getOrDefault(args[0],Blocks.AIR.defaultBlockState());
                case "hasChunkAt", "hasChunk" -> true;
                default -> throw new IllegalStateException(method.getName());
            });
        var portal = EndPortalFrameBlock.getOrCreatePortalShape();
        var check = center.offset(0,0,-2);
        var match = portal.find(world,check);
        if (match==null) throw new AssertionError("inward ring not found");
        var interior = pos(match.getFrontTopLeft().offset(-3,0,-3));
        blocks.put(check,frame(Direction.SOUTH,false));
        var empty = portal.find(world,check)==null;
        blocks.put(check,frame(Direction.NORTH,true));
        return List.of(interior,empty,portal.find(world,check)==null);
    }

    private static List<Integer> platform() {
        var writes = new HashMap<BlockPos,BlockState>();
        var level = (ServerLevelAccessor)Proxy.newProxyInstance(ServerLevelAccessor.class.getClassLoader(),
            new Class<?>[]{ServerLevelAccessor.class},(object,method,args) -> switch (method.getName()) {
                case "getBlockState" -> Blocks.END_STONE.defaultBlockState();
                case "setBlock" -> { writes.put(((BlockPos)args[0]).immutable(),(BlockState)args[1]); yield true; }
                default -> throw new IllegalStateException(method.getName());
            });
        EndPlatformFeature.createEndPlatform(level,ServerLevel.END_SPAWN_POINT.below(),false);
        var floor = writes.entrySet().stream().filter(e->e.getValue().is(Blocks.OBSIDIAN)).toList();
        var low = floor.getFirst().getKey().getY();
        return List.of(floor.size(),low,writes.size()-floor.size());
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var codec = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        var entityConstructor = ClientboundBlockEntityDataPacket.class.getDeclaredConstructor(BlockPos.class,BlockEntityType.class,CompoundTag.class);
        entityConstructor.setAccessible(true);
        var location = new BlockPos(15,64,-1);
        var fields = new LinkedHashMap<String,Object>();
        fields.put("portal",Block.getId(Blocks.END_PORTAL.defaultBlockState()));
        fields.put("eye_item",BuiltInRegistries.ITEM.getId(Items.ENDER_EYE));
        fields.put("block_entity",BuiltInRegistries.BLOCK_ENTITY_TYPE.getId(BlockEntityType.END_PORTAL));
        fields.put("end_spawn",pos(ServerLevel.END_SPAWN_POINT));
        fields.put("landing_platform",platform());
        fields.put("ring",pattern());
        var frames = new LinkedHashMap<String,Object>();
        for (var direction : List.of(Direction.NORTH,Direction.SOUTH,Direction.WEST,Direction.EAST)) {
            frames.put(direction.getName(),List.of(Block.getId(frame(direction,false)),Block.getId(frame(direction,true))));
        }
        fields.put("frames",frames);
        var packets = new LinkedHashMap<String,Object>();
        var examples = new LinkedHashMap<String,net.minecraft.network.protocol.Packet<? super ClientGamePacketListener>>();
        examples.put("eye",new ClientboundLevelEventPacket(1503,location,0,false));
        examples.put("open",new ClientboundLevelEventPacket(1038,location,0,true));
        examples.put("credits",new ClientboundGameEventPacket(ClientboundGameEventPacket.WIN_GAME,0f));
        examples.put("entity",entityConstructor.newInstance(location,BlockEntityType.END_PORTAL,new CompoundTag()));
        for (var entry : examples.entrySet()) {
            var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(),registry);
            codec.encode(buffer,entry.getValue());
            packets.put(entry.getKey(),ByteBufUtil.hexDump(buffer));
            buffer.release();
        }
        fields.put("packets",packets);
        fields.put("perform_respawn",ServerboundClientCommandPacket.Action.PERFORM_RESPAWN.ordinal());
        Files.writeString(Path.of(args[0]).resolve("end-portals-native.json"),new Gson().toJson(fields)+"\n");
    }
}
