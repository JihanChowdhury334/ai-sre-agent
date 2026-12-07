package shop.orders;

import java.lang.management.ManagementFactory;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicReference;

import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.FunctionCounter;
import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.Timer;
import io.micrometer.prometheusmetrics.PrometheusConfig;
import io.micrometer.prometheusmetrics.PrometheusMeterRegistry;
import org.springframework.stereotype.Component;

/**
 * Micrometer metrics named to match the Python services exactly, so Prometheus, Grafana and the agent
 * treat both implementations the same way.
 */
@Component
public class Telemetry {
    public final PrometheusMeterRegistry registry = new PrometheusMeterRegistry(PrometheusConfig.DEFAULT);
    private final AtomicReference<String> version = new AtomicReference<>();

    public Telemetry(Db db) {
        Gauge.builder("db_pool_in_use", db, d -> d.pool() == null ? 0 : d.pool().getActiveConnections()).register(registry);
        Gauge.builder("db_pool_max", db, Db::maxSize).register(registry);
        Gauge.builder("db_pool_waiting", db, d -> d.pool() == null ? 0 : d.pool().getThreadsAwaitingConnection()).register(registry);
        Gauge.builder("process_resident_memory_bytes", Telemetry::rssBytes).register(registry);
        var os = (com.sun.management.OperatingSystemMXBean) ManagementFactory.getOperatingSystemMXBean();
        FunctionCounter.builder("process_cpu_seconds", os, o -> o.getProcessCpuTime() / 1e9).register(registry);
    }

    public void setVersion(String v) {
        version.set(v);
    }

    /**
     * Prometheus text output. app_info is appended by hand: Micrometer strips the reserved "_info" suffix,
     * and the Python services (and the agent) expect app_info{version=...}.
     */
    public String scrape() {
        return registry.scrape()
                + "# HELP app_info Build info\n# TYPE app_info gauge\n"
                + "app_info{service=\"orders\",version=\"" + version.get() + "\"} 1.0\n";
    }

    public void request(String route, String method, int status, long nanos) {
        Counter.builder("http_requests").tag("route", route).tag("method", method).tag("status", String.valueOf(status))
                .register(registry).increment();
        Timer.builder("http_request_duration").tag("route", route)
                .serviceLevelObjectives(ms(10), ms(25), ms(50), ms(100), ms(250), ms(500), ms(1000), ms(2000), ms(5000))
                .register(registry).record(Duration.ofNanos(nanos));
    }

    public void downstream(String target, String outcome) {
        Counter.builder("downstream_requests").tag("target", target).tag("outcome", outcome).register(registry).increment();
    }

    private static Duration ms(long v) {
        return Duration.ofMillis(v);
    }

    static double rssBytes() {
        try {
            for (String line : Files.readAllLines(Path.of("/proc/self/status"))) {
                if (line.startsWith("VmRSS:")) return Long.parseLong(line.replaceAll("\\D", "")) * 1024.0;
            }
        } catch (Exception ignored) {
            // not on Linux
        }
        return Runtime.getRuntime().totalMemory();
    }
}
