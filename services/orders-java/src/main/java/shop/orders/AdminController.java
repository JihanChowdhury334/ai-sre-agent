package shop.orders;

import java.util.Map;

import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;

/** Health, metrics and admin endpoints, with the same contract and token rules as shopkit. */
@RestController
public class AdminController {
    static final String BAD_VERSION = "v1.5.0";
    private final Chaos chaos;
    private final Db db;
    private final Deploys deploys;
    private final Telemetry tel;
    private final JsonLog log;
    private final String adminToken = System.getenv().getOrDefault("ADMIN_TOKEN", "local-admin-token");
    private final String opsToken = System.getenv().getOrDefault("OPS_TOKEN", "local-ops-token");

    public AdminController(Chaos chaos, Db db, Deploys deploys, Telemetry tel, JsonLog log) {
        this.chaos = chaos;
        this.db = db;
        this.deploys = deploys;
        this.tel = tel;
        this.log = log;
        tel.setVersion(deploys.current());
    }

    private void checkAdmin(String token) {
        if (!adminToken.equals(token)) throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "bad admin token");
    }

    private void checkOps(String token) {
        if (!adminToken.equals(token) && !opsToken.equals(token)) throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "bad ops token");
    }

    private void setVersion(String v) {
        tel.setVersion(v);
    }

    @GetMapping("/health")
    public Map<String, Object> health() {
        return Map.of("status", "ok", "service", "orders", "version", deploys.current());
    }

    @GetMapping(value = "/metrics", produces = "text/plain; version=0.0.4; charset=utf-8")
    public String metrics() {
        return tel.registry.scrape();
    }

    @GetMapping("/admin/info")
    public Map<String, Object> info() {
        return Map.of("service", "orders", "version", deploys.current(), "deploys", deploys.recent());
    }

    @GetMapping("/admin/chaos")
    public Map<String, Object> getChaos(@RequestHeader(value = "x-admin-token", required = false) String token) {
        checkAdmin(token);
        var out = new java.util.HashMap<String, Object>();
        out.put("fault", chaos.fault());
        out.put("params", chaos.params());
        return out;
    }

    @PostMapping("/admin/chaos")
    @SuppressWarnings("unchecked")
    public Map<String, Object> setChaos(@RequestBody Map<String, Object> body,
                                        @RequestHeader(value = "x-admin-token", required = false) String token) {
        checkAdmin(token);
        String fault = String.valueOf(body.get("fault"));
        try {
            chaos.set(fault, (Map<String, Object>) body.get("params"));
        } catch (IllegalArgumentException e) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, e.getMessage());
        }
        if (fault.equals("bad_deploy")) {
            String v = chaos.str("version", BAD_VERSION);
            deploys.deploy(v, chaos.str("note", "release " + v.replaceFirst("^v", "")));
            setVersion(v);
            log.log("INFO", "deployed new version", "version", v);
        }
        if (fault.equals("unavailable")) log.log("CRITICAL", "worker process exited unexpectedly", "signal", "SIGKILL", "exit_code", 137);
        return Map.of("ok", true, "fault", fault);
    }

    @PostMapping("/admin/deploy")
    public Map<String, Object> deploy(@RequestBody Map<String, Object> body,
                                      @RequestHeader(value = "x-admin-token", required = false) String token) {
        checkAdmin(token);
        String v = String.valueOf(body.getOrDefault("version", "v1.4.3"));
        deploys.deploy(v, String.valueOf(body.getOrDefault("note", "config change")));
        setVersion(v);
        log.log("INFO", "deployed new version", "version", v);
        return Map.of("ok", true, "version", v);
    }

    @PostMapping("/admin/restart")
    public Map<String, Object> restart(@RequestHeader(value = "x-admin-token", required = false) String token) {
        checkOps(token);
        if (!chaos.is("bad_deploy")) chaos.clear();  // stop the fault first so in-flight requests can't re-leak
        int released = db.releaseLeaked();
        synchronized (chaos.leakedMemory) {
            chaos.leakedMemory.clear();
        }
        System.gc();
        log.log("WARNING", "service restarted", "released_connections", released);
        return Map.of("ok", true, "released_connections", released);
    }

    @PostMapping("/admin/rollback")
    public ResponseEntity<Map<String, Object>> rollback(@RequestHeader(value = "x-admin-token", required = false) String token) {
        checkOps(token);
        String prev = deploys.rollback();
        if (prev == null) throw new ResponseStatusException(HttpStatus.CONFLICT, "nothing to roll back to");
        if (chaos.is("bad_deploy")) chaos.clear();
        setVersion(prev);
        log.log("WARNING", "rolled back deploy", "version", prev);
        return ResponseEntity.ok(Map.of("ok", true, "version", prev));
    }

    @PostMapping("/admin/reset")
    public Map<String, Object> reset(@RequestHeader(value = "x-admin-token", required = false) String token) {
        checkAdmin(token);
        chaos.clear();
        db.releaseLeaked();
        synchronized (chaos.leakedMemory) {
            chaos.leakedMemory.clear();
        }
        System.gc();
        if (!deploys.current().equals(deploys.stable)) {
            deploys.deploy(deploys.stable, "reset to stable");
            setVersion(deploys.stable);
        }
        return Map.of("ok", true);
    }
}
