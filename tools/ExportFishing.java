/* Native 26.1 fishing metadata, open water and enchantment fixtures. */
import com.google.gson.Gson;
import com.google.gson.JsonParser;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.io.InputStreamReader;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.*;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.particles.ParticleTypes;
import net.minecraft.core.registries.*;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.game.ClientboundSetEntityDataPacket;
import net.minecraft.network.syncher.*;
import net.minecraft.resources.*;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.sounds.SoundSource;
import net.minecraft.tags.*;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EntityEvent;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.projectile.FishingHook;
import net.minecraft.world.item.*;
import net.minecraft.world.item.enchantment.*;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.levelgen.LegacyRandomSource;
import net.minecraft.world.level.material.*;

public final class ExportFishing {
    private static final BlockPos CENTER = new BlockPos(-1, 64, 16);

    private static class World extends ServerLevel {
        Map<BlockPos,BlockState> cells;
        World() { super(null,null,null,null,null,null,false,0L,List.of(),false); }
        @Override public BlockState getBlockState(BlockPos p) {
            return cells.getOrDefault(p,Blocks.AIR.defaultBlockState());
        }
        @Override public FluidState getFluidState(BlockPos p) { return getBlockState(p).getFluidState(); }
    }

    private static class Draws extends LegacyRandomSource {
        final List<List<Number>> trace = new ArrayList<>();
        Draws(long seed) { super(seed); }
        @Override public int nextInt(int bound) {
            int value=super.nextInt(bound);
            trace.add(List.of(bound,value));return value;
        }
        @Override public float nextFloat() {
            float value=super.nextFloat();
            trace.add(List.of(0,(int)(value*(1<<24))));return value;
        }
    }

    private static Field field(Class<?> owner, String name) throws Exception {
        var field=owner.getDeclaredField(name);field.setAccessible(true);return field;
    }

    private static void bind(Holder<?> holder,Collection<TagKey<?>> tags) throws Exception {
        var method=holder.getClass().getDeclaredMethod("bindTags",Collection.class);
        method.setAccessible(true);method.invoke(holder,tags);
    }

    private static LinkedHashSet<Identifier> tag(String kind, Identifier name) throws Exception {
        String path="data/"+name.getNamespace()+"/tags/"+kind+"/"+name.getPath()+".json";
        var result=new LinkedHashSet<Identifier>();
        try(var stream=new InputStreamReader(Objects.requireNonNull(ExportFishing.class.getClassLoader()
                .getResourceAsStream(path)),StandardCharsets.UTF_8)) {
            for(var value:JsonParser.parseReader(stream).getAsJsonObject().getAsJsonArray("values")) {
                String entry=value.isJsonObject()?value.getAsJsonObject().get("id").getAsString():value.getAsString();
                if (entry.startsWith("#")) result.addAll(tag(kind,Identifier.parse(entry.substring(1))));
                else result.add(Identifier.parse(entry));
            }
        }
        return result;
    }

    private static String metadata(EntityDataAccessor<Integer> hooked,EntityDataAccessor<Boolean> bite) {
        var buffer=new RegistryFriendlyByteBuf(Unpooled.buffer(),RegistryAccess.EMPTY);
        try {
            var values=List.<SynchedEntityData.DataValue<?>>of(
                SynchedEntityData.DataValue.create(hooked,301),SynchedEntityData.DataValue.create(bite,true));
            ClientboundSetEntityDataPacket.STREAM_CODEC.encode(buffer,new ClientboundSetEntityDataPacket(1000,values));
            return ByteBufUtil.hexDump(buffer);
        } finally { buffer.release(); }
    }

    private static void openWater(Map<String,Object> data, Path directory) throws Exception {
        var unsafe=(sun.misc.Unsafe)field(sun.misc.Unsafe.class,"theUnsafe").get(null);
        var world=(World)unsafe.allocateInstance(World.class);world.cells=new HashMap<>();
        var hook=(FishingHook)unsafe.allocateInstance(FishingHook.class);
        field(Entity.class,"level").set(hook,world);
        var classify=FishingHook.class.getDeclaredMethod("getOpenWaterTypeForBlock",BlockPos.class);
        var check=FishingHook.class.getDeclaredMethod("calculateOpenWater",BlockPos.class);
        classify.setAccessible(true);check.setAccessible(true);
        for(var fluid:List.of(Fluids.WATER,Fluids.FLOWING_WATER))
            bind(BuiltInRegistries.FLUID.wrapAsHolder(fluid),List.of(FluidTags.WATER));

        int count=Block.BLOCK_STATE_REGISTRY.size();
        var packed=new byte[(count+3)/4];
        for(int id=0;id<count;id++) {
            var state=Block.stateById(id);
            world.cells.put(CENTER,state);
            int kind=switch(classify.invoke(hook,CENTER).toString()) {
                case "ABOVE_WATER" -> 1;
                case "INSIDE_WATER" -> 2;
                case "INVALID" -> 0;
                default -> throw new IllegalStateException("unknown open water category");
            };
            packed[id/4]|=(byte)(kind<<(2*(id%4)));
        }
        Files.write(directory.resolve("open_water.bin"),packed);

        var cases=new ArrayList<Object>();
        var water=Blocks.WATER.defaultBlockState();
        var states=List.of(Blocks.AIR.defaultBlockState(),Blocks.CAVE_AIR.defaultBlockState(),water,
            water.setValue(LiquidBlock.LEVEL,1),Blocks.OAK_SLAB.defaultBlockState().setValue(BlockStateProperties.WATERLOGGED,true),
            Blocks.LILY_PAD.defaultBlockState(),Blocks.KELP.defaultBlockState(),Blocks.SAND.defaultBlockState());
        for(int layer=-1;layer<=2;layer++) for(var replacement:states) for(boolean full:new boolean[]{false,true}) {
            world.cells.clear();
            for(int y=-1;y<=0;y++) for(int x=-2;x<=2;x++) for(int z=-2;z<=2;z++)
                world.cells.put(CENTER.offset(x,y,z),water);
            if(full) for(int x=-2;x<=2;x++) for(int z=-2;z<=2;z++)
                world.cells.put(CENTER.offset(x,layer,z),replacement);
            else world.cells.put(CENTER.offset(2,layer,-2),replacement);
            cases.add(List.of(layer,Block.getId(replacement),full,check.invoke(hook,CENTER)));
        }
        data.put("open_cases",cases);
    }

    private static void enchants(Map<String,Object> data) throws Exception {
        var lookup=VanillaRegistries.createLookup();
        for(var pending:BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup)) pending.apply();
        var registry=lookup.lookupOrThrow(Registries.ENCHANTMENT);
        var options=new ArrayList<Holder<Enchantment>>();
        for(var name:tag("enchantment",EnchantmentTags.ON_RANDOM_LOOT.location()))
            options.add(registry.getOrThrow(ResourceKey.create(Registries.ENCHANTMENT,name)));
        var exclusive=new HashMap<TagKey<Enchantment>,Set<Identifier>>();
        var primary=new HashMap<TagKey<Item>,Set<Identifier>>();
        for(var entry:options) {
            var enchantment=entry.value();
            var conflict=enchantment.exclusiveSet().unwrapKey().orElse(null);
            if(conflict!=null&&!exclusive.containsKey(conflict))
                exclusive.put(conflict,tag("enchantment",conflict.location()));
            var itemTag=enchantment.definition().primaryItems().orElse(enchantment.getSupportedItems()).unwrapKey().orElse(null);
            if(itemTag!=null&&!primary.containsKey(itemTag))
                primary.put(itemTag,tag("item",itemTag.location()));
        }
        for(var entry:options) {
            var id=entry.unwrapKey().orElseThrow().identifier();
            bind(entry,new ArrayList<>(exclusive.keySet().stream().filter(t -> exclusive.get(t).contains(id)).toList()));
        }
        for(var item:List.of(Items.BOOK,Items.BOW,Items.FISHING_ROD)) {
            var id=BuiltInRegistries.ITEM.getKey(item);
            bind(BuiltInRegistries.ITEM.wrapAsHolder(item),new ArrayList<>(primary.keySet().stream()
                .filter(t -> primary.get(t).contains(id)).toList()));
        }
        var compatibility=new TreeMap<String,List<String>>();
        for(var entry:options) {
            var blocked=new ArrayList<String>();
            for(var other:options) if(!Enchantment.areCompatible(entry,other)) blocked.add(key(other));
            compatibility.put(key(entry),blocked);
        }
        var profiles=new LinkedHashMap<String,Object>();var fixtures=new ArrayList<Object>();
        for(var item:List.of(Items.BOOK,Items.BOW,Items.FISHING_ROD)) {
            String name=BuiltInRegistries.ITEM.getKey(item).getPath();
            var stack=new ItemStack(item);
            int value=stack.get(DataComponents.ENCHANTABLE).value();
            int lower=Math.round((30+1)*.85f);
            int upper=Math.round((30+1+2*(value/4))*1.15f);
            var levels=new ArrayList<Object>();
            for(int level=lower;level<=upper;level++)
                levels.add(EnchantmentHelper.getAvailableEnchantmentResults(level,stack,options.stream()).stream()
                    .map(choice -> List.of(key(choice.enchantment()),choice.level(),choice.enchantment().value().getWeight())).toList());
            profiles.put(name,List.of(value,lower,levels));
            for(int i=0;i<48;i++) {
                var rng=new Draws(i*3319L+54321L);
                var result=EnchantmentHelper.enchantItem(rng,stack.copy(),30,options.stream());
                var selected=EnchantmentHelper.getEnchantmentsForCrafting(result);
                var sorted=new TreeMap<String,Integer>();
                for(var enchantment:selected.keySet()) sorted.put(key(enchantment),selected.getLevel(enchantment));
                if(sorted.isEmpty())throw new IllegalStateException("empty fishing treasure enchantments for "+name);
                fixtures.add(List.of(name,BuiltInRegistries.ITEM.getKey(result.getItem()).getPath(),rng.trace,sorted));
            }
        }
        data.put("enchants",profiles);data.put("incompatible",compatibility);data.put("enchant_cases",fixtures);
    }

    private static String key(Holder<Enchantment> holder) {
        return holder.unwrapKey().orElseThrow().identifier().getPath();
    }

    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();Bootstrap.bootStrap();
        var output=Path.of(args[0]);var data=new LinkedHashMap<String,Object>();
        var hooked=(EntityDataAccessor<Integer>)field(FishingHook.class,"DATA_HOOKED_ENTITY").get(null);
        var bite=(EntityDataAccessor<Boolean>)field(FishingHook.class,"DATA_BITING").get(null);
        var type=EntityType.FISHING_BOBBER;
        data.put("entity",List.of(BuiltInRegistries.ENTITY_TYPE.getId(type),type.getWidth(),type.getHeight(),
            type.clientTrackingRange()*16,type.updateInterval()));
        data.put("metadata",List.of(hooked.id(),EntityDataSerializers.getSerializedId(hooked.serializer()),
            bite.id(),EntityDataSerializers.getSerializedId(bite.serializer())));
        data.put("metadata_hex",metadata(hooked,bite));
        data.put("stored_component",BuiltInRegistries.DATA_COMPONENT_TYPE.getId(DataComponents.STORED_ENCHANTMENTS));
        data.put("reel_event",EntityEvent.FISHING_ROD_REEL_IN);
        data.put("sound_category",SoundSource.NEUTRAL.ordinal());
        data.put("particles",List.of(ParticleTypes.BUBBLE,ParticleTypes.FISHING,ParticleTypes.SPLASH).stream()
            .map(BuiltInRegistries.PARTICLE_TYPE::getId).toList());
        openWater(data,output);enchants(data);
        Files.writeString(output.resolve("native-fishing.json"),new Gson().toJson(data));
    }
}
