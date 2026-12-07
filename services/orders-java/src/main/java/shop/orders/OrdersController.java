package shop.orders;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.SQLException;
import java.time.Duration;
import java.util.Map;

import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.ResponseStatus;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;

/** The front door: validate the user, save the order, charge it through payments. */
@RestController
public class OrdersController {
    private final Db db;
    private final Chaos chaos;
    private final Telemetry tel;
    private final JsonLog log;
    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(2)).build();
    private final String usersUrl = System.getenv().getOrDefault("USERS_URL", "http://localhost:8001");
    private final String paymentsUrl = System.getenv().getOrDefault("PAYMENTS_URL", "http://localhost:8003");

    public record NewOrder(Integer user_id, Double amount) {}

    public OrdersController(Db db, Chaos chaos, Telemetry tel, JsonLog log) throws SQLException {
        this.db = db;
        this.chaos = chaos;
        this.tel = tel;
        this.log = log;
        db.query("CREATE TABLE IF NOT EXISTS orders (id SERIAL PRIMARY KEY, user_id INT NOT NULL, amount NUMERIC(10,2) NOT NULL, "
                + "status TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT now())", null);
    }

    private HttpResponse<String> call(String target, HttpRequest req) {
        HttpResponse<String> resp;
        try {
            resp = http.send(req, HttpResponse.BodyHandlers.ofString());
        } catch (Exception e) {
            tel.downstream(target, "error");
            log.log("ERROR", "call to " + target + " failed", "target", target, "error", e.getClass().getSimpleName() + ": " + e.getMessage());
            throw new ResponseStatusException(HttpStatus.BAD_GATEWAY, target + " unreachable");
        }
        if (resp.statusCode() >= 500) {
            tel.downstream(target, "error");
            log.log("ERROR", target + " returned " + resp.statusCode(), "target", target, "status", resp.statusCode());
            throw new ResponseStatusException(HttpStatus.BAD_GATEWAY, target + " error");
        }
        tel.downstream(target, "ok");
        return resp;
    }

    @PostMapping("/orders")
    @ResponseStatus(HttpStatus.CREATED)
    public Map<String, Object> create(@RequestBody NewOrder body) throws SQLException {
        if (body.user_id() == null || body.amount() == null || body.amount() <= 0) {
            throw new ResponseStatusException(HttpStatus.UNPROCESSABLE_CONTENT, "user_id and a positive amount are required");
        }
        chaos.tick();
        var user = call("users", HttpRequest.newBuilder(URI.create(usersUrl + "/users/" + body.user_id()))
                .timeout(Duration.ofSeconds(2)).GET().build());
        if (user.statusCode() == 404) throw new ResponseStatusException(HttpStatus.NOT_FOUND, "user not found");
        Integer id = db.query("INSERT INTO orders (user_id, amount, status) VALUES (?, ?, 'pending') RETURNING id",
                rs -> rs.getInt(1), body.user_id(), body.amount());
        String charge = "{\"order_id\": " + id + ", \"amount\": " + body.amount() + "}";
        call("payments", HttpRequest.newBuilder(URI.create(paymentsUrl + "/payments")).timeout(Duration.ofSeconds(2))
                .header("Content-Type", "application/json").POST(HttpRequest.BodyPublishers.ofString(charge)).build());
        db.query("UPDATE orders SET status = 'paid' WHERE id = ?", null, id);
        return Map.of("id", id, "status", "paid");
    }

    @GetMapping("/orders/{order_id}")
    public Map<String, Object> get(@PathVariable("order_id") int orderId) throws SQLException {
        chaos.tick();
        Map<String, Object> row = db.query("SELECT id, user_id, amount, status FROM orders WHERE id = ?",
                rs -> Map.of("id", rs.getInt(1), "user_id", rs.getInt(2), "amount", rs.getDouble(3), "status", rs.getString(4)), orderId);
        if (row == null) throw new ResponseStatusException(HttpStatus.NOT_FOUND, "order not found");
        return row;
    }
}
