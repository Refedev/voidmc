/* Capture small hopper behavior and protocol fixtures from the Java 26.1 JAR. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.chat.Component;
import net.minecraft.network.protocol.game.ClientboundOpenScreenPacket;
import net.minecraft.network.protocol.game.GameProtocols;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.inventory.MenuType;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.HopperBlock;
import net.minecraft.world.level.block.entity.BlockEntityType;
import net.minecraft.world.level.block.entity.FurnaceBlockEntity;
import net.minecraft.world.level.block.entity.HopperBlockEntity;

public final class ExportHoppers {
    private static HopperBlockEntity hopper() {
        return new HopperBlockEntity(BlockPos.ZERO, Blocks.HOPPER.defaultBlockState());
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var lookup = VanillaRegistries.createLookup();
        for (var pending : BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup)) pending.apply();
        var result = new LinkedHashMap<String,Object>();
        result.put("menu", BuiltInRegistries.MENU.getId(MenuType.HOPPER));
        result.put("block_entity", BuiltInRegistries.BLOCK_ENTITY_TYPE.getId(BlockEntityType.HOPPER));
        result.put("slots", HopperBlockEntity.HOPPER_CONTAINER_SIZE);
        result.put("move_ticks", HopperBlockEntity.MOVE_ITEM_SPEED);
        var box = hopper().getSuckAabb();
        result.put("suction", List.of(box.minX, box.minY, box.minZ, box.maxX, box.maxY, box.maxZ));
        result.put("item_size", List.of(EntityType.ITEM.getWidth(), EntityType.ITEM.getHeight()));
        var states = new LinkedHashMap<String,List<Integer>>();
        var block = Blocks.HOPPER.defaultBlockState();
        for (var direction : Direction.values()) {
            if (direction == Direction.UP) continue;
            var oriented = block.setValue(HopperBlock.FACING, direction);
            states.put(direction.getName(), List.of(Block.getId(oriented.setValue(HopperBlock.ENABLED,true)),
                                                    Block.getId(oriented.setValue(HopperBlock.ENABLED,false))));
        }
        result.put("states", states);

        var furnace = new FurnaceBlockEntity(BlockPos.ZERO, Blocks.FURNACE.defaultBlockState());
        result.put("furnace_slots", List.of(furnace.getSlotsForFace(Direction.UP),
            furnace.getSlotsForFace(Direction.EAST), furnace.getSlotsForFace(Direction.DOWN)));
        result.put("fuel_slot_bottom_extract", List.of(
            furnace.canTakeItemThroughFace(1, new ItemStack(Items.BUCKET), Direction.DOWN),
            furnace.canTakeItemThroughFace(1, new ItemStack(Items.WATER_BUCKET), Direction.DOWN),
            furnace.canTakeItemThroughFace(1, new ItemStack(Items.COAL), Direction.DOWN)));

        var cooldown = HopperBlockEntity.class.getDeclaredField("cooldownTime");
        cooldown.setAccessible(true);
        var first = hopper();
        var second = hopper();
        HopperBlockEntity.addItem(first, second, new ItemStack(Items.IRON_INGOT, 2), Direction.UP);
        int peerCooldown = cooldown.getInt(second);
        var other = hopper();
        HopperBlockEntity.addItem(null, other, new ItemStack(Items.IRON_INGOT, 2), null);
        result.put("received_cooldowns", List.of(peerCooldown, cooldown.getInt(other)));
        first.setItem(1, new ItemStack(Items.IRON_INGOT, 2));
        HopperBlockEntity.addItem(null, first, new ItemStack(Items.IRON_INGOT), Direction.UP);
        result.put("first_empty_before_match", List.of(first.getItem(0).getCount(), first.getItem(1).getCount()));

        var nameMethod = HopperBlockEntity.class.getDeclaredMethod("getDefaultName");
        nameMethod.setAccessible(true);
        var name = (Component)nameMethod.invoke(first);
        var registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var codec = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(), registry);
        codec.encode(buffer, new ClientboundOpenScreenPacket(3, MenuType.HOPPER, name));
        result.put("open_screen", ByteBufUtil.hexDump(buffer));
        buffer.release();
        Files.writeString(Path.of(args[0]), new Gson().toJson(result) + "\n");
    }
}
