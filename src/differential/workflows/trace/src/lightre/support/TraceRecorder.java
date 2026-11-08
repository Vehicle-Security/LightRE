package lightre.support;

import capstone.api.Instruction;
import com.github.unidbg.Emulator;
import com.github.unidbg.Module;
import com.github.unidbg.TraceHook;
import com.github.unidbg.arm.context.Arm64RegisterContext;
import com.github.unidbg.listener.TraceCodeListener;
import com.github.unidbg.pointer.UnidbgPointer;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Reusable unidbg code tracer for ARM64 dispatch investigations.
 *
 * The ordinary trace summary is useful for function recovery, but it loses the
 * ordered control-flow decisions needed by a dispatcher.  This recorder keeps
 * every control-transfer instruction observed in the selected module range,
 * including direct, indirect, conditional and return edges.  It deliberately
 * records addresses and register values as strings so JSON output cannot lose
 * unsigned ARM64 values through a JavaScript-sized number.
 */
public final class TraceRecorder implements AutoCloseable {
    private static final Pattern HEX = Pattern.compile("(?:#)?(?:0x[0-9a-fA-F]+|[0-9]+)");
    private static final Pattern REGISTER = Pattern.compile("\\bx([0-9]{1,2})\\b");

    private final Emulator<?> emulator;
    private final Module module;
    private final long begin;
    private final long end;
    private final int maxJumps;
    private final List<Jump> jumps = new ArrayList<>();
    private long instructionCount;
    private long droppedJumps;
    private Jump pending;
    private TraceHook hook;

    public TraceRecorder(Emulator<?> emulator, Module module, long begin, long end,
                         int maxJumps) {
        if (emulator == null || module == null) {
            throw new IllegalArgumentException("emulator and module are required");
        }
        if (begin < module.base || end <= begin || end > module.base + module.size) {
            throw new IllegalArgumentException("trace range must be inside module");
        }
        this.emulator = emulator;
        this.module = module;
        this.begin = begin;
        this.end = end;
        this.maxJumps = maxJumps <= 0 ? 1_000_000 : maxJumps;
    }

    /** Start instruction tracing. Call {@link #close()} after the emulation. */
    public synchronized void start() {
        if (hook != null) {
            return;
        }
        hook = emulator.traceCode(begin, end, new TraceCodeListener() {
            @Override
            public void onInstruction(Emulator<?> current, long address, Instruction instruction) {
                record(current, address, instruction);
            }
        });
    }

    private synchronized void record(Emulator<?> current, long address, Instruction instruction) {
        instructionCount++;
        if (pending != null) {
            long fallthrough = pending.pc + pending.size;
            if (address == pending.target) {
                pending.taken = true;
            } else if (address == fallthrough) {
                pending.taken = false;
            }
            pending = null;
        }

        String mnemonic = instruction.getMnemonic() == null
                ? "" : instruction.getMnemonic().toLowerCase(Locale.ROOT);
        String opStr = instruction.getOpStr() == null ? "" : instruction.getOpStr();
        Transfer transfer = transfer(current, mnemonic, opStr);
        if (transfer == null) {
            return;
        }
        if (jumps.size() >= maxJumps) {
            droppedJumps++;
            return;
        }
        Jump jump = new Jump();
        jump.sequence = jumps.size();
        jump.pc = hex(address);
        jump.pc_rva = inModule(address) ? hex(address - module.base) : null;
        jump.size = instruction.getSize();
        jump.mnemonic = mnemonic;
        jump.op_str = opStr;
        jump.target_kind = transfer.kind;
        jump.target = transfer.target == null ? null : hex(transfer.target);
        jump.target_rva = transfer.target != null && inModule(transfer.target)
                ? hex(transfer.target - module.base) : null;
        jump.taken = transfer.conditional ? null
                : transfer.target == null ? null : Boolean.TRUE;
        jump.registers = registers(current);
        jump.bytes = bytes(instruction.getBytes());
        jumps.add(jump);
        if (transfer.conditional && transfer.target != null) {
            pending = jump;
        }
    }

    private Transfer transfer(Emulator<?> current, String mnemonic, String opStr) {
        boolean conditional = mnemonic.startsWith("b.") || mnemonic.equals("cbz")
                || mnemonic.equals("cbnz") || mnemonic.equals("tbz") || mnemonic.equals("tbnz");
        boolean direct = mnemonic.equals("b") || mnemonic.equals("bl") || conditional;
        boolean indirect = mnemonic.equals("br") || mnemonic.equals("blr")
                || mnemonic.equals("ret") || mnemonic.equals("eret") || mnemonic.equals("drps");
        if (!direct && !indirect) {
            return null;
        }
        Transfer transfer = new Transfer();
        transfer.conditional = conditional;
        transfer.kind = conditional ? "conditional" : indirect ? "indirect" : "direct";
        if (direct) {
            transfer.target = parseImmediate(opStr);
        } else {
            Matcher matcher = REGISTER.matcher(opStr);
            int register = mnemonic.equals("ret") ? 30
                    : matcher.find() ? Integer.parseInt(matcher.group(1)) : -1;
            if (register >= 0 && current.getContext() instanceof Arm64RegisterContext) {
                transfer.target = ((Arm64RegisterContext) current.getContext()).getXLong(register);
            }
            if (mnemonic.equals("ret")) {
                transfer.kind = "return";
            }
        }
        return transfer;
    }

    private Map<String, String> registers(Emulator<?> current) {
        Map<String, String> values = new LinkedHashMap<>();
        if (!(current.getContext() instanceof Arm64RegisterContext)) {
            return values;
        }
        Arm64RegisterContext context = (Arm64RegisterContext) current.getContext();
        for (int index = 0; index < 8; index++) {
            values.put("x" + index, hex(context.getXLong(index)));
        }
        values.put("x16", hex(context.getXLong(16)));
        values.put("x17", hex(context.getXLong(17)));
        values.put("x29", hex(context.getXLong(29)));
        values.put("x30", hex(context.getXLong(30)));
        UnidbgPointer sp = context.getStackPointer();
        if (sp != null) {
            values.put("sp", hex(sp.peer));
        }
        return values;
    }

    private Long parseImmediate(String operands) {
        Matcher matcher = HEX.matcher(operands);
        Long value = null;
        while (matcher.find()) {
            String token = matcher.group().replace("#", "");
            try {
                value = token.startsWith("0x") || token.startsWith("0X")
                        ? Long.parseUnsignedLong(token.substring(2), 16)
                        : Long.parseLong(token);
            } catch (NumberFormatException ignored) {
                // An unparseable operand remains explicitly unknown.
            }
        }
        return value;
    }

    private boolean inModule(long address) {
        return address >= module.base && address < module.base + module.size;
    }

    private static String hex(long value) {
        return String.format(Locale.ROOT, "0x%016x", value);
    }

    private static String bytes(byte[] data) {
        if (data == null) {
            return "";
        }
        StringBuilder result = new StringBuilder(data.length * 2);
        for (byte value : data) {
            result.append(String.format(Locale.ROOT, "%02x", value & 0xff));
        }
        return result.toString();
    }

    public synchronized List<Jump> getJumps() {
        return new ArrayList<>(jumps);
    }

    public synchronized long getInstructionCount() {
        return instructionCount;
    }

    public synchronized long getDroppedJumps() {
        return droppedJumps;
    }

    public synchronized boolean isComplete() {
        return droppedJumps == 0;
    }

    @Override
    public synchronized void close() {
        if (hook != null) {
            hook.stopTrace();
            hook = null;
        }
    }

    private static final class Transfer {
        private String kind;
        private Long target;
        private boolean conditional;
    }

    /** Public fields are intentional: Gson can serialize this without adapters. */
    public static final class Jump {
        public int sequence;
        public String pc;
        public String pc_rva;
        public int size;
        public String mnemonic;
        public String op_str;
        public String target_kind;
        public String target;
        public String target_rva;
        public Boolean taken;
        public Map<String, String> registers;
        public String bytes;
    }
}
