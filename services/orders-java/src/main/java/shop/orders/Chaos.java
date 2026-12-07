package shop.orders;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;

import org.springframework.stereotype.Component;

/** Fault injection state. Only reachable through the admin-token protected /admin/chaos endpoint. */
@Component
public class Chaos {
    public static final Set<String> FAULTS = Set.of("memory_leak", "cpu_hog", "db_conn_leak", "slow_db", "bad_deploy", "unavailable");

    private volatile String fault;
    private volatile Map<String, Object> params = Map.of();
    final List<byte[]> leakedMemory = new ArrayList<>();
    final List<Connection> leakedConns = new ArrayList<>();

    public synchronized void set(String f, Map<String, Object> p) {
        if (!FAULTS.contains(f)) throw new IllegalArgumentException("unknown fault '" + f + "'");
        fault = f;
        params = p == null ? Map.of() : p;
    }

    public synchronized void clear() {
        fault = null;
        params = Map.of();
    }

    public boolean is(String f) {
        return f.equals(fault);
    }

    public String fault() {
        return fault;
    }

    public Map<String, Object> params() {
        return params;
    }

    public double num(String key, double def) {
        Object v = params.get(key);
        return v instanceof Number n ? n.doubleValue() : def;
    }

    public String str(String key, String def) {
        Object v = params.get(key);
        return v == null ? def : v.toString();
    }

    /** Per-request side effects for faults that live in the request path. */
    public void tick() {
        if (is("memory_leak")) {
            double chunkMb = num("chunk_mb", 2);
            synchronized (leakedMemory) {
                if (leakedMemory.size() * chunkMb < num("cap_mb", 700)) {
                    byte[] block = new byte[(int) (chunkMb * 1024 * 1024)];
                    for (int i = 0; i < block.length; i += 4096) block[i] = 1;  // touch pages so RSS grows
                    leakedMemory.add(block);
                }
            }
        } else if (is("cpu_hog")) {
            long end = System.nanoTime() + (long) (num("burn_ms", 60) * 1_000_000);
            long x = 0;
            while (System.nanoTime() < end) x++;
        }
    }
}
