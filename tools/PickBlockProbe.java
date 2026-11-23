import java.lang.reflect.Proxy;
import java.util.Optional;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.level.LevelReader;
import net.minecraft.world.level.block.Block;

/** Run with the official 26.1 classpath. This probe supplies no saved block entities. */
public class PickBlockProbe {
    public static void main(String[] args) {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var lookup = net.minecraft.data.registries.VanillaRegistries.createLookup();
        for (var pending : BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup)) pending.apply();
        for (var type : BuiltInRegistries.ENTITY_TYPE) {
            int id = net.minecraft.world.item.SpawnEggItem.byId(type)
                .map(holder -> BuiltInRegistries.ITEM.getId(holder.value())).orElse(0);
            if (type==net.minecraft.world.entity.EntityType.ARMOR_STAND)
                id = BuiltInRegistries.ITEM.getId(net.minecraft.world.item.Items.ARMOR_STAND);
            System.out.println("entity_pick "+BuiltInRegistries.ENTITY_TYPE.getKey(type)+" "+id);
        }
        var access = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var reader = (LevelReader) Proxy.newProxyInstance(LevelReader.class.getClassLoader(),
            new Class<?>[]{LevelReader.class}, (proxy,method,arguments) -> switch (method.getName()) {
                case "registryAccess" -> access;
                case "getBlockEntity" -> method.getReturnType()==Optional.class ? Optional.empty() : null;
                default -> throw new UnsupportedOperationException(method.toString());
            });
        for (var state : Block.BLOCK_STATE_REGISTRY) {
            var row = new StringBuilder("pick ").append(Block.getId(state));
            for (boolean data : new boolean[]{false,true}) {
                var stack = state.getCloneItemStack(reader,BlockPos.ZERO,data);
                row.append(" ").append(stack.isEmpty()?0:BuiltInRegistries.ITEM.getId(stack.getItem()));
                if (!stack.isEmpty() && stack.getCount()!=1) throw new AssertionError(stack);
                for (var entry : stack.getComponentsPatch().entrySet()) {
                    if (entry.getKey()!=DataComponents.BLOCK_STATE || entry.getValue().isEmpty())
                        throw new AssertionError(state+" "+entry);
                    stack.get(DataComponents.BLOCK_STATE).properties().forEach((k,v) -> row.append(",").append(k).append("=").append(v));
                }
            }
            System.out.println(row);
        }
    }
}
