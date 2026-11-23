import java.lang.reflect.*;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.entity.*;

public class ExportBabyEntities {
    @SuppressWarnings({"rawtypes","unchecked"})
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var jar=java.nio.file.Path.of(EntityType.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        var hash=java.util.HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256")
            .digest(java.nio.file.Files.readAllBytes(jar)));
        if(!hash.equals("bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840"))throw new AssertionError(hash);
        System.out.println("jar "+hash);
        var field=EntityType.class.getDeclaredField("factory");
        field.setAccessible(true);
        var unsafeField=sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        unsafeField.setAccessible(true);
        var unsafe=(sun.misc.Unsafe)unsafeField.get(null);
        var level=(net.minecraft.server.level.ServerLevel)unsafe.allocateInstance(net.minecraft.server.level.ServerLevel.class);
        var lookup=net.minecraft.data.registries.VanillaRegistries.createLookup();
        for(var pending:BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup))pending.apply();
        var registries=new ArrayList<net.minecraft.core.Registry<?>>();
        for(var source:lookup.listRegistries().toList()) {
            var registry=new net.minecraft.core.MappedRegistry(source.key(),com.mojang.serialization.Lifecycle.stable());
            for(var holder:source.listElements().toList())
                registry.register(holder.key(),holder.value(),net.minecraft.core.RegistrationInfo.BUILT_IN);
            registries.add(registry.freeze());
        }
        set(level,net.minecraft.world.level.Level.class,"registryAccess",new net.minecraft.core.RegistryAccess.ImmutableRegistryAccess(registries));
        var define=Entity.class.getDeclaredMethod("defineSynchedData",net.minecraft.network.syncher.SynchedEntityData.Builder.class);
        define.setAccessible(true);
        var dimensions=LivingEntity.class.getDeclaredMethod("getDefaultDimensions",Pose.class);
        dimensions.setAccessible(true);
        for(var type:BuiltInRegistries.ENTITY_TYPE) {
            Mob mob=null;
            try {
                var factory=(EntityType.EntityFactory)field.get(type);
                var entity=factory.create(type,level);
                if(!(entity instanceof Mob))continue;
                // Keep constructor results; state below is prepared without ticking a world.
                mob=(Mob)entity;
            } catch(Throwable error) {
                Class<?> actual=null;
                for(var frame:error.getStackTrace()) {
                    if(frame.getMethodName().equals("<init>") && frame.getClassName().startsWith("net.minecraft.world.entity.")) {
                        var candidate=Class.forName(frame.getClassName());
                        if(Mob.class.isAssignableFrom(candidate) && !Modifier.isAbstract(candidate.getModifiers())) actual=candidate;
                    }
                }
                if(actual!=null)mob=(Mob)unsafe.allocateInstance(actual);
            }
            if(mob==null)continue;
            try {
                if(mob instanceof AgeableMob) {
                    var breed=mob.getClass().getMethod("getBreedOffspring",net.minecraft.server.level.ServerLevel.class,AgeableMob.class);
                    var owner=breed.getDeclaringClass();
                    var path="/"+owner.getName().replace('.','/')+".class";
                    var model=java.lang.classfile.ClassFile.of().parse(owner.getResourceAsStream(path).readAllBytes());
                    var descriptor=java.lang.invoke.MethodType.methodType(breed.getReturnType(),breed.getParameterTypes()).descriptorString();
                    var method=model.methods().stream().filter(m -> m.methodName().equalsString("getBreedOffspring")
                        && m.methodType().equalsString(descriptor)).findFirst().orElseThrow();
                    var instructions=method.code().orElseThrow().elementStream()
                        .filter(e -> e instanceof java.lang.classfile.Instruction)
                        .map(e -> ((java.lang.classfile.Instruction)e).opcode()).toList();
                    if(instructions.equals(List.of(java.lang.classfile.Opcode.ACONST_NULL,java.lang.classfile.Opcode.ARETURN)))
                        System.out.println("no_egg_offspring "+BuiltInRegistries.ENTITY_TYPE.getKey(type));
                }
                // ZombieVillager defines village data through a biome-dependent
                // constructor. Its native baby dimensions are a fixed constant.
                if(mob instanceof net.minecraft.world.entity.monster.zombie.ZombieVillager) {
                    var baby=net.minecraft.world.entity.monster.zombie.ZombieVillager.class.getDeclaredField("BABY_DIMENSIONS");
                    baby.setAccessible(true);
                    var size=(EntityDimensions)baby.get(null);
                    System.out.println("baby "+BuiltInRegistries.ENTITY_TYPE.getKey(type)+" "+size.width()+" "+size.height()+" false "+size.eyeHeight());
                    continue;
                }
                set(mob,Entity.class,"type",type);
                set(mob,Entity.class,"level",level);
                set(mob,Entity.class,"position",net.minecraft.world.phys.Vec3.ZERO);
                set(mob,Entity.class,"random",net.minecraft.util.RandomSource.create(0));
                set(mob,Entity.class,"dimensions",type.getDimensions());
                var builder=new net.minecraft.network.syncher.SynchedEntityData.Builder(mob);
                String[] base={"DATA_SHARED_FLAGS_ID","DATA_AIR_SUPPLY_ID","DATA_CUSTOM_NAME","DATA_CUSTOM_NAME_VISIBLE",
                               "DATA_SILENT","DATA_NO_GRAVITY","DATA_POSE","DATA_TICKS_FROZEN"};
                Object[] values={(byte)0,300,Optional.empty(),false,false,false,Pose.STANDING,0};
                for(int index=0;index<base.length;index++) {
                    var dataField=Entity.class.getDeclaredField(base[index]);
                    dataField.setAccessible(true);
                    builder.define((net.minecraft.network.syncher.EntityDataAccessor)dataField.get(null),values[index]);
                }
                define.invoke(mob,builder);
                set(mob,Entity.class,"entityData",builder.build());
                if(mob instanceof AgeableMob)set(mob,AgeableMob.class,"age",-24000);
                if(mob instanceof net.minecraft.world.entity.animal.equine.AbstractChestedHorse)
                    set(mob,net.minecraft.world.entity.animal.equine.AbstractChestedHorse.class,
                        "babyDimensions",type.getDimensions().scale(.5f));
                // All native setBaby implementations write their shared-data flag
                // before attempting world-dependent attribute/dimension updates.
                try { mob.setBaby(true); } catch(Throwable ignored) {}
                if(!mob.isBaby()) {
                    System.out.println("adult_only "+BuiltInRegistries.ENTITY_TYPE.getKey(type));
                    continue;
                }
                var size=(EntityDimensions)dimensions.invoke(mob,Pose.STANDING);
                System.out.println("baby "+BuiltInRegistries.ENTITY_TYPE.getKey(type)+" "+size.width()+" "+size.height()
                    +" "+(mob instanceof AgeableMob)+" "+size.eyeHeight());
            } catch(Throwable error) {
                System.out.println("failed "+BuiltInRegistries.ENTITY_TYPE.getKey(type)+" "+error+" "+error.getCause());
            }
        }
    }
    static void set(Object object,Class<?> owner,String name,Object value) throws Exception {
        var field=owner.getDeclaredField(name);
        field.setAccessible(true);
        field.set(object,value);
    }
}
