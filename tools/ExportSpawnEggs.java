import java.util.Locale;
import net.minecraft.SharedConstants;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.ai.attributes.Attributes;
import net.minecraft.world.entity.ai.attributes.DefaultAttributes;
import net.minecraft.world.item.SpawnEggItem;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.BlockGetter;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.phys.Vec3;

/** Export registry defaults for item-created living entities in the official 26.1 jar. */
public class ExportSpawnEggs {
    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var jar=java.nio.file.Path.of(EntityType.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        var hash=java.util.HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256")
            .digest(java.nio.file.Files.readAllBytes(jar)));
        if(!hash.equals("bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840"))
            throw new AssertionError("Expected the pinned 26.1 jar");
        System.out.println("jar "+hash);
        for (var pending : BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(VanillaRegistries.createLookup()))
            pending.apply();
        for (var type : BuiltInRegistries.ENTITY_TYPE) {
            var egg = SpawnEggItem.byId(type);
            if (egg.isEmpty() || !DefaultAttributes.hasSupplier(type)) continue;
            var attrs = DefaultAttributes.getSupplier((EntityType<? extends LivingEntity>)type);
            System.out.printf(Locale.ROOT,"egg %d %s %.8f %b%n",BuiltInRegistries.ITEM.getId(egg.get().value()),
                BuiltInRegistries.ENTITY_TYPE.getKey(type),attrs.getBaseValue(Attributes.MAX_HEALTH),
                type.isAllowedInPeaceful());
        }
        var reader = (BlockGetter)java.lang.reflect.Proxy.newProxyInstance(BlockGetter.class.getClassLoader(),
            new Class<?>[]{BlockGetter.class},(proxy,method,arguments) -> switch(method.getName()) {
                case "getBlockState" -> Blocks.AIR.defaultBlockState();
                case "getFluidState" -> net.minecraft.world.level.material.Fluids.EMPTY.defaultFluidState();
                case "getBlockEntity" -> null;
                case "getHeight" -> 384;
                case "getMinY" -> -64;
                default -> throw new UnsupportedOperationException(method.toString());
            });
        var gson = new com.google.gson.Gson();
        var horizontal = net.minecraft.world.level.block.state.BlockBehaviour.class.getDeclaredMethod("getMaxHorizontalOffset");
        var vertical = net.minecraft.world.level.block.state.BlockBehaviour.class.getDeclaredMethod("getMaxVerticalOffset");
        horizontal.setAccessible(true);
        vertical.setAccessible(true);
        for (var state : Block.BLOCK_STATE_REGISTRY) {
            var offset = state.getOffset(BlockPos.ZERO);
            var boxes = state.getShape(reader,BlockPos.ZERO).move(-offset.x,-offset.y,-offset.z).toAabbs();
            var rows = new java.util.ArrayList<double[]>();
            for(var box:boxes) rows.add(new double[]{box.minX,box.minY,box.minZ,box.maxX,box.maxY,box.maxZ});
            var flags = state.hasOffsetFunction()?1:0;
            if(state.getOffset(new BlockPos(13,0,17)).y!=0.) flags=2;
            System.out.println("outline "+Block.getId(state)+" "+flags+":"+horizontal.invoke(state.getBlock())
                +":"+vertical.invoke(state.getBlock())+" "+gson.toJson(rows));
            if(state.hasOffsetFunction()) {
                for(var pos:java.util.List.of(new BlockPos(13,0,17),new BlockPos(-5,9,-8))) {
                    var shift=state.getOffset(pos);
                    System.out.println("offset "+Block.getId(state)+" "+pos.getX()+" "+pos.getY()+" "+pos.getZ()
                        +" "+shift.x+" "+shift.y+" "+shift.z);
                }
            }
        }
    }
}
