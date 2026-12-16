/* Sample gateway feature geometry, state and actual protocol 775 packet bodies. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.lang.reflect.Proxy;
import java.nio.file.*;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.*;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.game.*;
import net.minecraft.server.Bootstrap;
import net.minecraft.util.RandomSource;
import net.minecraft.util.Util;
import net.minecraft.world.entity.PositionMoveRotation;
import net.minecraft.world.entity.Relative;
import net.minecraft.world.phys.Vec3;
import net.minecraft.world.level.WorldGenLevel;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.entity.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.levelgen.feature.*;
import net.minecraft.world.level.levelgen.feature.configurations.EndGatewayConfiguration;

public final class ExportEndGateway {
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var codec = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        var output = new LinkedHashMap<String,Object>();
        output.put("pearl", BuiltInRegistries.ENTITY_TYPE.getId(net.minecraft.world.entity.EntityType.ENDER_PEARL));
        var vehicles = new TreeMap<String,Object>();
        for (var type : BuiltInRegistries.ENTITY_TYPE) {
            String key = BuiltInRegistries.ENTITY_TYPE.getKey(type).getPath();
            if (key.endsWith("_boat") || key.endsWith("_raft") || key.endsWith("minecart")) {
                vehicles.put(key,List.of(BuiltInRegistries.ENTITY_TYPE.getId(type),
                    (double)type.getWidth(),(double)type.getHeight()));
            }
        }
        output.put("vehicles",vehicles);
        var rows = new ArrayList<Object>();
        var level = (WorldGenLevel)Proxy.newProxyInstance(WorldGenLevel.class.getClassLoader(),
            new Class<?>[]{WorldGenLevel.class}, (self,method,a)-> switch(method.getName()) {
                case "setBlock" -> {
                    var pos=(BlockPos)a[0];
                    rows.add(List.of(pos.getX(),pos.getY(),pos.getZ(),Block.getId((BlockState)a[1])));
                    yield true;
                }
                case "getBlockEntity" -> null;
                default -> throw new IllegalStateException(method.getName());
            });
        Feature.END_GATEWAY.place(new FeaturePlaceContext<>(Optional.empty(),level,null,
            RandomSource.create(42),BlockPos.ZERO,EndGatewayConfiguration.delayedExitSearch()));
        output.put("cells",rows);
        output.put("type",BuiltInRegistries.BLOCK_ENTITY_TYPE.getId(BlockEntityType.END_GATEWAY));
        output.put("block",BuiltInRegistries.BLOCK.getId(Blocks.END_GATEWAY));
        var pos = new BlockPos(-1,75,16);
        var gateway = new TheEndGatewayBlockEntity(pos,Blocks.END_GATEWAY.defaultBlockState());
        var age = TheEndGatewayBlockEntity.class.getDeclaredField("age");
        age.setAccessible(true);
        var examples = new LinkedHashMap<String,net.minecraft.network.protocol.Packet<? super ClientGamePacketListener>>();
        var constructor = ClientboundBlockEntityDataPacket.class.getDeclaredConstructor(BlockPos.class,BlockEntityType.class,net.minecraft.nbt.CompoundTag.class);
        constructor.setAccessible(true);
        examples.put("new",constructor.newInstance(pos,BlockEntityType.END_GATEWAY,gateway.getUpdateTag(registry)));
        gateway.setExitPosition(new BlockPos(1010,74,-55),false);
        age.setLong(gateway,215);
        examples.put("paired",constructor.newInstance(pos,BlockEntityType.END_GATEWAY,gateway.getUpdateTag(registry)));
        examples.put("cooldown",new ClientboundBlockEventPacket(pos,Blocks.END_GATEWAY,1,0));
        examples.put("create",new ClientboundLevelEventPacket(3000,pos,0,false));
        var target = new Vec3(-12.5, 64, 88.5);
        var relative = Relative.union(Relative.DELTA, Relative.ROTATION);
        examples.put("driver",ClientboundTeleportEntityPacket.teleport(321,
            new PositionMoveRotation(target,Vec3.ZERO,0,0),relative,false));
        examples.put("passenger",ClientboundTeleportEntityPacket.teleport(321,
            new PositionMoveRotation(target,new Vec3(0.25,0,-0.75),90,12),Set.of(),false));
        for (var e : examples.entrySet()) {
            var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(),registry);
            codec.encode(buffer,e.getValue());
            output.put(e.getKey(),ByteBufUtil.hexDump(buffer));
            buffer.release();
        }
        var orders = new TreeMap<String,Object>();
        for (long seed:new long[]{42L,-12345L,0L,100000000000L}) {
            var indices = new ArrayList<Integer>();
            for(int i=0;i<20;i++) indices.add(i);
            Util.shuffle(indices,RandomSource.createThreadLocalInstance(seed));
            Collections.reverse(indices);
            var positions = new ArrayList<Object>();
            for(int i:indices) {
                double angle = 2 * (-Math.PI + Math.PI / 20 * i);
                positions.add(List.of((int)Math.floor(96*Math.cos(angle)),75,(int)Math.floor(96*Math.sin(angle))));
            }
            orders.put(String.valueOf(seed),positions);
        }
        output.put("rings",orders);
        Files.writeString(Path.of(args[0],"end-gateway.json"),new Gson().toJson(output));
    }
}
