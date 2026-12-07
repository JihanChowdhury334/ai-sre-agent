package shop.orders;

import java.io.IOException;
import java.util.concurrent.ThreadLocalRandom;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;
import org.springframework.web.servlet.HandlerMapping;

/** Records request metrics and applies request-path faults (unavailable, bad_deploy). Mirrors shopkit's middleware. */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE)
public class ObserveFilter extends OncePerRequestFilter {
    private final Chaos chaos;
    private final Telemetry tel;
    private final JsonLog log;
    private final Deploys deploys;

    public ObserveFilter(Chaos chaos, Telemetry tel, JsonLog log, Deploys deploys) {
        this.chaos = chaos;
        this.tel = tel;
        this.log = log;
        this.deploys = deploys;
    }

    @Override
    protected void doFilterInternal(HttpServletRequest req, HttpServletResponse res, FilterChain chain)
            throws ServletException, IOException {
        String path = req.getRequestURI();
        if (path.startsWith("/admin") || path.equals("/error")) {
            chain.doFilter(req, res);
            return;
        }
        if (chaos.is("unavailable")) {  // a dead process: nothing answers, metrics included
            json(res, 503, "{\"detail\": \"service unavailable\"}");
            return;
        }
        if (path.equals("/metrics")) {
            chain.doFilter(req, res);
            return;
        }
        long start = System.nanoTime();
        int status = 500;
        try {
            if (chaos.is("bad_deploy") && !path.equals("/health")
                    && ThreadLocalRandom.current().nextDouble() < chaos.num("error_rate", 0.45)) {
                log.log("ERROR", "unhandled exception in request handler", "path", path, "version", deploys.current(),
                        "error", chaos.str("error", "KeyError: 'currency' in serialize_response()"));
                json(res, 500, "{\"detail\": \"internal error\"}");
            } else {
                chain.doFilter(req, res);
                status = res.getStatus();
            }
        } catch (Exception e) {
            Throwable root = e;
            while (root.getCause() != null) root = root.getCause();
            log.log("ERROR", "request failed", "path", path, "error", root.getClass().getSimpleName() + ": " + root.getMessage());
            if (!res.isCommitted()) json(res, 500, "{\"detail\": \"internal error\"}");
        } finally {
            Object pattern = req.getAttribute(HandlerMapping.BEST_MATCHING_PATTERN_ATTRIBUTE);
            tel.request(pattern != null ? pattern.toString() : path, req.getMethod(), status, System.nanoTime() - start);
        }
    }

    static void json(HttpServletResponse res, int status, String body) throws IOException {
        res.setStatus(status);
        res.setContentType("application/json");
        res.getWriter().write(body);
    }
}
