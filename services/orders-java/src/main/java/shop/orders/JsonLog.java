package shop.orders;

import java.io.FileWriter;
import java.io.IOException;
import java.io.Writer;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;

import org.springframework.stereotype.Component;

/** JSON-lines logs to stdout and LOG_DIR/orders.log, in the same shape as the Python services. */
@Component
public class JsonLog {
    private final Writer file;

    public JsonLog() throws IOException {
        this(Path.of(System.getenv().getOrDefault("LOG_DIR", "./logs")));
    }

    JsonLog(Path dir) throws IOException {
        Files.createDirectories(dir);
        this.file = new FileWriter(dir.resolve("orders.log").toFile(), true);
    }

    public synchronized void log(String level, String msg, Object... kv) {
        Map<String, Object> e = new LinkedHashMap<>();
        e.put("ts", java.math.BigDecimal.valueOf(System.currentTimeMillis(), 3));  // epoch seconds, plain decimal like Python
        e.put("service", "orders");
        e.put("level", level);
        e.put("msg", msg);
        for (int i = 0; i + 1 < kv.length; i += 2) e.put(String.valueOf(kv[i]), kv[i + 1]);
        String line = toJson(e);
        System.out.println(line);
        try {
            file.write(line + "\n");
            file.flush();
        } catch (IOException ignored) {
            // logging must never take the service down
        }
    }

    static String toJson(Map<String, Object> m) {
        StringBuilder sb = new StringBuilder("{");
        boolean first = true;
        for (var en : m.entrySet()) {
            if (!first) sb.append(", ");
            first = false;
            sb.append('"').append(esc(en.getKey())).append("\": ");
            Object v = en.getValue();
            if (v instanceof Number || v instanceof Boolean) sb.append(v);
            else if (v == null) sb.append("null");
            else sb.append('"').append(esc(v.toString())).append('"');
        }
        return sb.append('}').toString();
    }

    static String esc(String s) {
        return s.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n");
    }
}
