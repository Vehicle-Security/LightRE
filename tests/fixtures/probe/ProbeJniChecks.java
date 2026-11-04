package com.github.unidbg.linux.android.dvm;

import com.github.unidbg.linux.android.dvm.apk.Apk;
import com.github.unidbg.linux.android.dvm.array.ArrayObject;
import com.github.unidbg.linux.android.dvm.array.ByteArray;
import com.github.unidbg.linux.android.dvm.array.IntArray;
import com.sun.jna.Pointer;
import java.util.Map;
import lightre.support.ProbeJni;

/** Uses real unidbg object/signature classes; does not instantiate a native emulator. */
public final class ProbeJniChecks {
    private static final String OWNER = "example/Target";

    private static final class MemoryVM extends BaseVM {
        MemoryVM() { super(null, null); }
        @Override public Pointer getJavaVM() { throw new UnsupportedOperationException(); }
        @Override public Pointer getJNIEnv() { throw new UnsupportedOperationException(); }
        @Override byte[] loadLibraryData(Apk apk, String name) {
            throw new UnsupportedOperationException();
        }
    }

    private static final class MissingJni extends AbstractJni {
        @Override
        public DvmObject<?> callObjectMethod(BaseVM vm, DvmObject<?> receiver,
                                             String signature, VarArg arguments) {
            if (signature.equals(OWNER + "->known()Ljava/lang/String;")) {
                return new StringObject(vm, "actual implementation");
            }
            if (signature.equals(OWNER + "->crash()Ljava/lang/Object;")) {
                throw new IllegalStateException("real execution failure");
            }
            throw new UnsupportedOperationException(signature);
        }
    }

    private static final class Arguments extends VarArg {
        Arguments(BaseVM vm, DvmMethod method, DvmObject<?> argument) {
            super(vm, method);
            args.add(vm.addLocalObject(argument));
        }
    }

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private static DvmObject<?> call(Jni jni, MemoryVM vm, DvmObject<?> receiver,
                                     String member) {
        return jni.callObjectMethod(vm, receiver, OWNER + "->" + member, (VarArg) null);
    }

    public static void main(String[] args) {
        MemoryVM vm = new MemoryVM();
        DvmClass type = vm.resolveClass(OWNER);
        DvmObject<?> first = type.newObject("first");
        DvmObject<?> second = type.newObject("second");
        ProbeJni.ProbeResult probe = ProbeJni.wrap(null, vm, new MissingJni(), true);
        Jni jni = probe.jni;
        switch (args[0]) {
            case "descriptors": {
                DvmObject<?> text = call(jni, vm, first, "label()Ljava/lang/String;");
                require(text instanceof StringObject, "JNI strings must be StringObject, not null");
                require(text.getValue() instanceof String, "StringObject needs usable string data");
                DvmMethod metadata = new DvmMethod(type, "label", "()Ljava/lang/String;", false);
                require(jni.callObjectMethod(vm, first, metadata, (VarArg) null) instanceof StringObject,
                        "DvmMethod metadata must also resolve the JNI return descriptor");
                DvmObject<?> bytes = call(jni, vm, first, "bytes()[B");
                require(bytes instanceof ByteArray, "byte array must support unidbg array operations");
                require(((ByteArray) bytes).length() == ((byte[]) bytes.getValue()).length,
                        "byte array contents and length must agree");
                require(call(jni, vm, first, "numbers()[I") instanceof IntArray,
                        "int array must use the real unidbg array wrapper");
                require(call(jni, vm, first, "labels()[Ljava/lang/String;") instanceof ArrayObject,
                        "reference array must support object array operations");
                DvmObject<?> service = call(jni, vm, first, "service()Lexample/Service;");
                require(service != null && service.getObjectType().getClassName().equals("example/Service"),
                        "object placeholder must match its declared class");
                DvmObject<?> constructed = jni.newObject(vm, type, OWNER + "-><init>()V", (VarArg) null);
                require(constructed != null && constructed.getObjectType() == type,
                        "constructor must return an instance despite its void JNI descriptor");
                break;
            }
            case "state": {
                String getter = "service()Lexample/Service;";
                DvmObject<?> service = call(jni, vm, first, getter);
                require(service == call(jni, vm, first, getter), "repeated getter changed object identity");
                require(service != call(jni, vm, second, getter), "different receivers shared instance state");
                String counter = OWNER + "->counter:I";
                jni.setIntField(vm, first, counter, 37);
                require(jni.getIntField(vm, first, counter) == 37, "field write was not retained");
                require(jni.getIntField(vm, second, counter) != 37, "instance field leaked across receivers");
                DvmField field = new DvmField(type, "counter", "I", false);
                require(jni.getIntField(vm, first, field) == 37,
                        "DvmField and string signature did not address the same field");
                String label = OWNER + "->label:Ljava/lang/String;";
                DvmObject<?> value = new StringObject(vm, "written value");
                jni.setObjectField(vm, first, label, value);
                require(jni.getObjectField(vm, first, label) == value, "object field lost its assigned identity");
                jni.setObjectField(vm, first, label, null);
                require(jni.getObjectField(vm, first, label) == null, "explicit null field write was replaced");
                require(jni.getObjectField(vm, second, label) instanceof StringObject,
                        "uninitialized reference field needs a typed probe value");
                break;
            }
            case "errors": {
                require(call(jni, vm, first, "known()Ljava/lang/String;").getValue()
                                .equals("actual implementation"), "probe replaced a successful delegate result");
                require(probe.gaps.isEmpty(), "successful delegate was marked as a gap");
                try {
                    call(jni, vm, first, "crash()Ljava/lang/Object;");
                    throw new AssertionError("probe swallowed a real execution failure");
                } catch (IllegalStateException expected) {
                    require(expected.getMessage().equals("real execution failure"), "exception was replaced");
                }
                ProbeJni.ProbeResult strict = ProbeJni.wrap(null, vm, new MissingJni(), false);
                try {
                    call(strict.jni, vm, first, "label()Ljava/lang/String;");
                    throw new AssertionError("strict mode used a synthetic answer");
                } catch (UnsupportedOperationException expected) {
                    require(strict.gaps.size() == 1, "strict failure lost its diagnostic");
                }
                break;
            }
            case "evidence": {
                String signature = OWNER + "->service()Lexample/Service;";
                call(jni, vm, first, "service()Lexample/Service;");
                call(jni, vm, first, "service()Lexample/Service;");
                require(probe.gaps.size() == 2, "repeated synthetic calls must remain visible");
                for (Map<String, Object> gap : probe.gaps) {
                    require(signature.equals(gap.get("signature")), "full JNI signature is missing");
                    require(gap.get("kind") != null, "gap classification is missing");
                    require(gap.get("probe_answer") != null, "actual synthetic answer is missing");
                    require(gap.get("reason") instanceof String
                                    && !((String) gap.get("reason")).isEmpty(),
                            "synthetic answer needs an explicit reason");
                }
                break;
            }
            case "services": {
                DvmClass contextType = vm.resolveClass("android/content/Context");
                DvmObject<?> context = contextType.newObject("probe context");
                DvmMethod method = new DvmMethod(contextType, "getSystemService",
                        "(Ljava/lang/String;)Ljava/lang/Object;", false);
                DvmObject<?> phone = jni.callObjectMethod(null, context, method,
                        new Arguments(vm, method, new StringObject(vm, "phone")));
                DvmObject<?> repeated = jni.callObjectMethod(null, context, method,
                        new Arguments(vm, method, new StringObject(vm, "phone")));
                DvmObject<?> wifi = jni.callObjectMethod(null, context, method,
                        new Arguments(vm, method, new StringObject(vm, "wifi")));
                require(phone.getObjectType().getClassName().equals("android/telephony/TelephonyManager"),
                        "phone service must have the investigated Android service type");
                require(wifi.getObjectType().getClassName().equals("android/net/wifi/WifiManager"),
                        "wifi service must have a different usable service type");
                require(phone == repeated, "equal service names must preserve object identity");
                require(phone != wifi, "distinct service arguments must not share a placeholder");
                require(probe.gaps.size() == 3, "service substitutions must retain every call");
                require(probe.gaps.get(0).get("args").toString().contains("phone")
                                && probe.gaps.get(2).get("args").toString().contains("wifi"),
                        "diagnostics lost the decoded VarArg service argument");
                break;
            }
            case "builtins": {
                // Delegate known Java operations to unidbg unchanged. This catches
                // placeholders with a correct class name but incompatible Java backing types.
                ProbeJni.ProbeResult builtinProbe = ProbeJni.wrap(null, vm, new AbstractJni() {}, true);
                Jni builtin = builtinProbe.jni;
                DvmObject<?> list = call(builtin, vm, first, "items()Ljava/util/ArrayList;");
                require(builtin.callIntMethodV(vm, list, "java/util/ArrayList->size()I", (VaList) null) == 0,
                        "array-list placeholder is incompatible with unidbg's size implementation");
                require(builtin.callBooleanMethodV(vm, list, "java/util/ArrayList->isEmpty()Z", (VaList) null),
                        "array-list placeholder size and emptiness disagree");
                DvmObject<?> integer = call(builtin, vm, first, "integer()Ljava/lang/Integer;");
                require(builtin.callIntMethod(vm, integer, "java/lang/Integer->intValue()I", (VarArg) null) == 0,
                        "integer placeholder is incompatible with unidbg's unboxing implementation");
                DvmObject<?> bool = call(builtin, vm, first, "bool()Ljava/lang/Boolean;");
                require(!builtin.callBooleanMethod(vm, bool, "java/lang/Boolean->booleanValue()Z", (VarArg) null),
                        "boolean placeholder is incompatible with unidbg's unboxing implementation");
                DvmObject<?> number = call(builtin, vm, first, "number()Ljava/lang/Long;");
                require(builtin.callLongMethod(vm, number, "java/lang/Long->longValue()J", (VarArg) null) == 0L,
                        "long placeholder is incompatible with unidbg's unboxing implementation");
                DvmObject<?> clazz = call(builtin, vm, first, "type()Ljava/lang/Class;");
                DvmObject<?> name = builtin.callObjectMethod(vm, clazz,
                        "java/lang/Class->getName()Ljava/lang/String;", (VarArg) null);
                require(clazz instanceof DvmClass && name instanceof StringObject
                                && !((String) name.getValue()).isEmpty(),
                        "class placeholder is incompatible with unidbg's reflection implementation");
                try {
                    builtin.toReflectedMethod(vm, type, new DvmMethod(type, "label", "()Ljava/lang/String;", false));
                    throw new AssertionError("reflection operation must not fabricate a string as a Method");
                } catch (UnsupportedOperationException expected) {
                    // Unsupported reflective method construction stays a real unresolved gap.
                }
                break;
            }
            default: throw new AssertionError("unknown scenario: " + args[0]);
        }
        System.out.println("Probe scenario passed: " + args[0]);
    }
}
