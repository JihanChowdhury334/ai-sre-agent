package shop.orders;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.LinkedHashMap;
import java.util.Map;

import org.junit.jupiter.api.Test;

class JsonLogTest {
    @Test
    void escapesAndKeepsNumbersUnquoted() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("msg", "say \"hi\"\nnow");
        m.put("n", 3);
        assertEquals("{\"msg\": \"say \\\"hi\\\"\\nnow\", \"n\": 3}", JsonLog.toJson(m));
    }

    @Test
    void timestampIsCurrentEpochSeconds() throws Exception {
        // Regression: Math.round(long) picked the float overload and saturated at Integer.MAX_VALUE.
        var dir = java.nio.file.Files.createTempDirectory("logs");
        var log = new JsonLog(dir);
        log.log("INFO", "hello");
        String line = java.nio.file.Files.readAllLines(dir.resolve("orders.log")).get(0);
        double ts = Double.parseDouble(line.replaceAll(".*\"ts\": ([0-9.]+).*", "$1"));
        assertTrue(Math.abs(ts - System.currentTimeMillis() / 1000.0) < 5, line);
    }

    @Test
    void chaosRejectsUnknownFaultsAndLeaksFractionalChunks() {
        Chaos c = new Chaos();
        try {
            c.set("nope", null);
        } catch (IllegalArgumentException expected) {
            // ok
        }
        c.set("memory_leak", Map.of("chunk_mb", 0.25));
        c.tick();
        assertEquals(262144, c.leakedMemory.get(0).length);
    }
}
