package shop.orders;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import org.springframework.stereotype.Component;

/** Deploy history, as a CD system would record it. */
@Component
public class Deploys {
    final String stable = System.getenv().getOrDefault("APP_VERSION", "v1.4.2");
    private final List<Map<String, Object>> history = new ArrayList<>();

    public Deploys() {
        deploy(stable, "service start");
    }

    public synchronized void deploy(String version, String note) {
        Map<String, Object> d = new LinkedHashMap<>();
        d.put("version", version);
        d.put("at", System.currentTimeMillis() / 1000.0);
        d.put("note", note);
        history.add(d);
    }

    public synchronized String current() {
        return (String) history.get(history.size() - 1).get("version");
    }

    public synchronized String rollback() {
        if (history.size() < 2) return null;
        String prev = (String) history.get(history.size() - 2).get("version");
        deploy(prev, "rollback");
        return prev;
    }

    public synchronized List<Map<String, Object>> recent() {
        return new ArrayList<>(history.subList(Math.max(0, history.size() - 5), history.size()));
    }
}
