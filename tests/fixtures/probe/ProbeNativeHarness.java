package lightre;

import com.github.unidbg.AndroidEmulator;
import com.github.unidbg.arm.backend.Unicorn2Factory;
import com.github.unidbg.linux.android.AndroidEmulatorBuilder;
import com.github.unidbg.linux.android.dvm.AbstractJni;
import com.github.unidbg.linux.android.dvm.DvmObject;
import com.github.unidbg.linux.android.dvm.VM;
import com.google.gson.Gson;
import com.google.gson.JsonObject;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;
import lightre.support.ProbeJni;

/** Test-only harness: exercise the packaged probe through a real ARM64 JNI SO. */
public final class ProbeNativeHarness {
    public static void main(String[] args) throws Exception {
        Gson gson = new Gson();
        JsonObject request = gson.fromJson(Files.readString(Path.of(args[1])), JsonObject.class);
        boolean probing = request.get("mode").getAsString().equals("probe");
        Map<String, Object> observation = new LinkedHashMap<>();
        observation.put("entry", "Java_example_ProbeTarget_run: JNI (JNIEnv*, jobject) -> jint");
        observation.put("status", "error");
        observation.put("native_calls", 0);
        if (probing) observation.put("mode", "probe");
        Throwable failure = null;
        try (AndroidEmulator emulator = AndroidEmulatorBuilder.for64Bit()
                .setProcessName("lightre.probe.integration")
                .addBackendFactory(new Unicorn2Factory(true)).build()) {
            VM vm = emulator.createDalvikVM();
            ProbeJni.ProbeResult probe = ProbeJni.wrap(emulator, vm, new AbstractJni() {}, probing);
            vm.setJni(probe.jni);
            observation.put("missing_environment", probe.gaps);
            vm.loadLibrary(new File(args[0]), false);
            DvmObject<?> target = vm.resolveClass("example/ProbeTarget").newObject(null);
            int reached = target.callJniMethodInt(emulator, "run()I");
            observation.put("result", Map.of("reached", reached));
            // unidbg can stop emulation on a JNI failure and return -1 to Java.
            if (!probing && !probe.gaps.isEmpty()) {
                throw new IllegalStateException("Strict JNI execution stopped at an unimplemented call");
            }
            if (reached != 31) throw new IllegalStateException("Native fixture did not reach every checkpoint: " + reached);
            observation.put("native_calls", 1);
            observation.put("status", "returned");
        } catch (Throwable error) {
            failure = error;
            observation.put("error", error.toString());
        }
        Files.writeString(Path.of(args[2]), gson.toJson(observation), StandardCharsets.UTF_8);
        if (failure != null) throw new IllegalStateException("Native probe fixture failed", failure);
    }
}
