package lightre.support;

import com.github.unidbg.Emulator;
import com.github.unidbg.linux.android.dvm.AbstractJni;
import com.github.unidbg.linux.android.dvm.ArrayListObject;
import com.github.unidbg.linux.android.dvm.DvmClass;
import com.github.unidbg.linux.android.dvm.DvmField;
import com.github.unidbg.linux.android.dvm.DvmMethod;
import com.github.unidbg.linux.android.dvm.DvmObject;
import com.github.unidbg.linux.android.dvm.Jni;
import com.github.unidbg.linux.android.dvm.StringObject;
import com.github.unidbg.linux.android.dvm.VM;
import com.github.unidbg.linux.android.dvm.VarArg;
import com.github.unidbg.linux.android.dvm.array.ArrayObject;
import com.github.unidbg.linux.android.dvm.array.ByteArray;
import com.github.unidbg.linux.android.dvm.array.DoubleArray;
import com.github.unidbg.linux.android.dvm.array.FloatArray;
import com.github.unidbg.linux.android.dvm.array.IntArray;
import com.github.unidbg.linux.android.dvm.array.ShortArray;
import com.github.unidbg.linux.android.dvm.wrapper.DvmBoolean;
import com.github.unidbg.linux.android.dvm.wrapper.DvmInteger;
import com.github.unidbg.linux.android.dvm.wrapper.DvmLong;

import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;

/**
 * JNI investigation helper, never an implementation of the missing environment.
 * Probe substitutes typed, repeatable values only for UnsupportedOperationException;
 * strict preserves the delegate's failures. Save gaps and mark observations mode=probe.
 */
public final class ProbeJni {
    private final List<Map<String, Object>> gaps = Collections.synchronizedList(new ArrayList<>());
    private final Map<DvmObject<?>, Map<String, Object>> fields = new IdentityHashMap<>();
    private final Map<DvmObject<?>, Map<List<Object>, Object>> results = new IdentityHashMap<>();
    private final Emulator<?> emulator;
    private final VM vm;

    private ProbeJni(Emulator<?> emulator, VM vm) {
        this.emulator = emulator;
        this.vm = vm;
    }

    public static ProbeResult wrap(Emulator<?> emulator, VM vm, AbstractJni delegate, boolean fallbackEnabled) {
        ProbeJni probe = new ProbeJni(emulator, vm);
        Jni proxied = (Jni) Proxy.newProxyInstance(Jni.class.getClassLoader(), new Class<?>[]{Jni.class},
                (proxy, method, args) -> {
                    Call call = new Call(method, args);
                    try {
                        Object value = method.invoke(delegate, args);
                        if (fallbackEnabled && call.setter) probe.rememberField(call);
                        return value;
                    } catch (InvocationTargetException exception) {
                        Throwable cause = exception.getCause();
                        boolean missing = cause instanceof UnsupportedOperationException;
                        Map<String, Object> gap = probe.gap(call, cause, missing);
                        RuntimeException argumentError = null;
                        try {
                            call.readArguments();
                            gap.put("args", call.describeArguments());
                        } catch (RuntimeException error) {
                            argumentError = error;
                            gap.put("argument_error", String.valueOf(error));
                        }
                        if (!fallbackEnabled || !missing) {
                            gap.put("reason", fallbackEnabled ? "Real execution error; no substitution" : "Strict mode; no substitution");
                            probe.gaps.add(gap);
                            throw cause;
                        }
                        try {
                            if (argumentError != null) throw argumentError;
                            Answer answer = probe.fallback(call);
                            gap.put("probe_answer", describe(answer.value));
                            gap.put("reason", answer.reason);
                            gap.put("synthetic", true);
                            probe.gaps.add(gap);
                            return answer.value;
                        } catch (RuntimeException unsupported) {
                            gap.put("reason", "Cannot construct a typed substitute: " + unsupported);
                            probe.gaps.add(gap);
                            throw cause;
                        }
                    }
                });
        return new ProbeResult(proxied, probe.gaps);
    }

    private synchronized void rememberField(Call call) {
        fields.computeIfAbsent(call.receiver, key -> new LinkedHashMap<>()).put(call.signature, call.assigned);
    }

    private synchronized Answer fallback(Call call) {
        if (!call.field && !call.constructor && !call.method.getName().startsWith("call")) {
            throw new UnsupportedOperationException("No model for JNI operation " + call.method.getName());
        }
        if (call.field) {
            Map<String, Object> state = fields.computeIfAbsent(call.receiver, key -> new LinkedHashMap<>());
            if (call.setter) {
                state.put(call.signature, call.assigned);
                return new Answer(null, "Saved field value for this receiver");
            }
            if (state.containsKey(call.signature)) {
                return new Answer(state.get(call.signature), "Read saved field value for this receiver");
            }
            Object value = typedValue(call.type);
            state.put(call.signature, value);
            return new Answer(value, "Initial typed field placeholder; no target evidence");
        }
        if (call.constructor) {
            return new Answer(typedValue("L" + call.owner + ";"), "Fresh object of the constructed class");
        }
        Object receiverValue = call.receiver == null ? null : call.receiver.getValue();
        if (call.values.isEmpty()) {
            if (call.name.equals("getClass") && call.type.equals("Ljava/lang/Class;") && call.receiver != null) {
                return new Answer(call.receiver.getObjectType(), "Class of the existing receiver");
            }
            if (call.name.equals("getPackageName") && call.type.equals("Ljava/lang/String;")) {
                String name = vm.getPackageName();
                return cached(call, new StringObject(vm, name == null ? "lightre.probe" : name),
                        name == null ? "Synthetic package name; no APK evidence" : "Package name from the loaded APK");
            }
            if (receiverValue instanceof String) {
                String text = (String) receiverValue;
                if (call.name.equals("length") && call.type.equals("I")) return new Answer(text.length(), "Existing string length");
                if (call.name.equals("isEmpty") && call.type.equals("Z")) return new Answer(text.isEmpty(), "Existing string contents");
                if (call.name.equals("getBytes") && call.type.equals("[B")) {
                    return new Answer(new ByteArray(vm, text.getBytes(StandardCharsets.UTF_8)), "UTF-8 bytes of the existing string");
                }
            }
            if (call.name.equals("getApplicationContext") && call.type.equals("Landroid/content/Context;") && call.receiver != null) {
                return new Answer(call.receiver, "Reuse the context receiver during investigation");
            }
        }
        if (call.name.equals("getSystemService") && call.type.equals("Ljava/lang/Object;") && call.values.size() == 1) {
            String service = stringValue(call.values.get(0));
            String type = serviceType(service);
            if (type != null) return cached(call, vm.resolveClass(type).newObject(new LinkedHashMap<>()),
                    "Synthetic Android service object for " + service);
        }
        // Unknown reference results stay stable for the same receiver and arguments.
        // Constructors above always create fresh instances.
        Object value = typedValue(call.type);
        String reason = "Typed placeholder from JNI descriptor; interface semantics remain unknown";
        return value instanceof DvmObject<?> ? cached(call, value, reason) : new Answer(value, reason);
    }

    private Answer cached(Call call, Object initial, String reason) {
        List<Object> key = new ArrayList<>();
        key.add(call.signature);
        for (Object argument : call.values) {
            key.add(argument instanceof StringObject ? ((StringObject) argument).getValue() : argument);
        }
        Map<List<Object>, Object> state = results.computeIfAbsent(call.receiver, receiver -> new LinkedHashMap<>());
        if (state.containsKey(key)) return new Answer(state.get(key), "Reuse previous substitute for the same receiver and arguments");
        state.put(key, initial);
        return new Answer(initial, reason);
    }

    private Object typedValue(String type) {
        switch (type) {
            case "V": return null;
            case "Z": return false;
            case "B": return (byte) 0;
            case "C": return (char) 0;
            case "S": return (short) 0;
            case "I": return 0;
            case "J": return 0L;
            case "F": return 0F;
            case "D": return 0D;
            case "Ljava/lang/String;": return new StringObject(vm, "probe");
            case "Ljava/lang/Class;": return vm.resolveClass("java/lang/Object");
            case "Ljava/lang/Integer;": return DvmInteger.valueOf(vm, 0);
            case "Ljava/lang/Long;": return DvmLong.valueOf(vm, 0L);
            case "Ljava/lang/Boolean;": return DvmBoolean.valueOf(vm, false);
            case "Ljava/util/List;":
            case "Ljava/util/ArrayList;": return new ArrayListObject(vm, new ArrayList<>());
            case "[B": return new ByteArray(vm, new byte[0]);
            case "[S": return new ShortArray(vm, new short[0]);
            case "[I": return new IntArray(vm, new int[0]);
            case "[F": return new FloatArray(vm, new float[0]);
            case "[D": return new DoubleArray(vm, new double[0]);
            default:
                if (type.startsWith("[L") || type.startsWith("[[")) return new ArrayObject();
                if (type.startsWith("L") && type.endsWith(";")) {
                    String name = type.substring(1, type.length() - 1);
                    Object state;
                    switch (name) {
                        case "java/util/Set":
                        case "java/util/HashSet": state = new LinkedHashSet<>(); break;
                        case "java/util/Iterator": state = Collections.emptyIterator(); break;
                        case "java/util/Locale": state = java.util.Locale.ROOT; break;
                        case "java/util/UUID": state = new java.util.UUID(0, 0); break;
                        case "java/io/File": state = new java.io.File("probe"); break;
                        default: state = new LinkedHashMap<>();
                    }
                    return vm.resolveClass(name).newObject(state);
                }
                // Do not disguise unsupported primitive arrays as object arrays.
                throw new UnsupportedOperationException("No compatible unidbg value for " + type);
        }
    }

    private static String serviceType(String service) {
        if (service == null) return null;
        switch (service) {
            case "phone": return "android/telephony/TelephonyManager";
            case "wifi": return "android/net/wifi/WifiManager";
            case "connectivity": return "android/net/ConnectivityManager";
            case "location": return "android/location/LocationManager";
            case "sensor": return "android/hardware/SensorManager";
            case "power": return "android/os/PowerManager";
            default: return null;
        }
    }

    private static String stringValue(Object value) {
        return value instanceof StringObject ? ((StringObject) value).getValue() : null;
    }

    private static String describe(Object value) {
        if (value == null) return "null";
        if (value instanceof Character) return "char:" + (int) (Character) value;
        if (value instanceof DvmObject<?>) {
            DvmObject<?> object = (DvmObject<?>) value;
            return truncate((object.getObjectType() == null ? "array" : object.getObjectType().getClassName())
                    + ":" + object, 300);
        }
        return truncate(String.valueOf(value), 300);
    }

    private Map<String, Object> gap(Call call, Throwable cause, boolean missing) {
        Map<String, Object> gap = new LinkedHashMap<>();
        gap.put("jni", call.method.getName());
        gap.put("signature", call.signature);
        gap.put("kind", missing ? "unimplemented" : "execution_error");
        gap.put("family", call.name.equals("getSystemService") ? "system-service" : call.field ? "field" : "callback");
        gap.put("args", call.describeArguments());
        if (call.setter) gap.put("assigned", describe(call.assigned));
        gap.put("error", truncate(String.valueOf(cause), 300));
        if (emulator != null) {
            try {
                gap.put("location", "PC=" + emulator.getContext().getPCPointer()
                        + " LR=" + emulator.getContext().getLRPointer());
            } catch (RuntimeException ignored) {
                // JNI calls made without a CPU context still retain their signatures.
            }
        }
        return gap;
    }

    private static String truncate(String text, int limit) {
        return text.length() <= limit ? text : text.substring(0, limit) + "...";
    }

    private static final class Answer {
        final Object value;
        final String reason;

        Answer(Object value, String reason) {
            this.value = value;
            this.reason = reason;
        }
    }

    private static final class Call {
        final Method method;
        final String signature;
        final String owner;
        final String name;
        final String type;
        final DvmObject<?> receiver;
        final boolean field;
        final boolean setter;
        final boolean constructor;
        final Object assigned;
        final VarArg arguments;
        final List<Object> values = new ArrayList<>();

        Call(Method method, Object[] args) {
            this.method = method;
            String signature = "";
            VarArg arguments = null;
            DvmObject<?> receiver = null;
            if (args != null) {
                for (Object arg : args) {
                    if (arg instanceof DvmMethod) signature = ((DvmMethod) arg).getSignature();
                    else if (arg instanceof DvmField) {
                        DvmField value = (DvmField) arg;
                        signature = value.getDvmClass().getClassName() + "->" + value.getFieldName() + ":" + value.getFieldType();
                    } else if (arg instanceof String && ((String) arg).contains("->")) signature = (String) arg;
                    else if (arg instanceof VarArg) arguments = (VarArg) arg;
                }
                if (args.length > 1 && args[1] instanceof DvmObject<?>) receiver = (DvmObject<?>) args[1];
            }
            this.receiver = receiver;
            this.arguments = arguments;
            field = method.getName().contains("Field");
            setter = field && method.getName().startsWith("set");
            constructor = method.getName().startsWith("newObject") || method.getName().equals("allocObject");
            assigned = setter ? args[args.length - 1] : null;
            if (signature.isEmpty() && constructor && receiver instanceof DvmClass) {
                signature = ((DvmClass) receiver).getClassName() + "-><init>()V";
            }
            this.signature = signature;
            int arrow = signature.indexOf("->"), open = signature.indexOf('('), close = signature.indexOf(')'), colon = signature.lastIndexOf(':');
            owner = arrow < 0 ? "" : signature.substring(0, arrow);
            name = arrow < 0 ? method.getName() : signature.substring(arrow + 2, field && colon >= 0 ? colon : open < 0 ? signature.length() : open);
            type = field && colon >= 0 ? signature.substring(colon + 1) : close >= 0 ? signature.substring(close + 1) : "";
        }

        void readArguments() {
            int open = signature.indexOf('('), close = signature.indexOf(')');
            if (arguments == null || open < 0 || close < open) return;
            for (int offset = open + 1, index = 0; offset < close; index++) {
                char kind = signature.charAt(offset++);
                if (kind == 'L' || kind == '[') {
                    if (kind == '[') {
                        while (signature.charAt(offset) == '[') offset++;
                        kind = signature.charAt(offset++);
                    }
                    if (kind == 'L') offset = signature.indexOf(';', offset) + 1;
                    values.add(arguments.getObjectArg(index));
                } else {
                    switch (kind) {
                        case 'J': values.add(arguments.getLongArg(index)); break;
                        case 'F': values.add(arguments.getFloatArg(index)); break;
                        case 'D': values.add(arguments.getDoubleArg(index)); break;
                        default: values.add(arguments.getIntArg(index));
                    }
                }
            }
        }

        String describeArguments() {
            List<String> descriptions = new ArrayList<>();
            for (Object value : values) descriptions.add(describe(value));
            return truncate(descriptions.toString(), 600);
        }
    }

    public static final class ProbeResult {
        public final Jni jni;
        public final List<Map<String, Object>> gaps;

        ProbeResult(Jni jni, List<Map<String, Object>> gaps) {
            this.jni = jni;
            this.gaps = gaps;
        }
    }
}
