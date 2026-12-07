package shop.orders;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;

import javax.sql.DataSource;

import com.zaxxer.hikari.HikariDataSource;
import com.zaxxer.hikari.HikariPoolMXBean;
import org.springframework.stereotype.Component;

/** Postgres access with the same chaos hooks as shopkit.db: slow queries and leaked connections. */
@Component
public class Db {
    static final long SLOW_QUERY_MS = 250;
    private final HikariDataSource ds;
    private final Chaos chaos;
    private final JsonLog log;

    public Db(DataSource ds, Chaos chaos, JsonLog log) {
        this.ds = (HikariDataSource) ds;
        this.chaos = chaos;
        this.log = log;
    }

    public interface RowMapper<T> { T map(ResultSet rs) throws SQLException; }

    public <T> T query(String sql, RowMapper<T> mapper, Object... args) throws SQLException {
        maybeLeak();
        try (Connection c = ds.getConnection()) {
            long start = System.nanoTime();
            if (chaos.is("slow_db")) {
                try (PreparedStatement ps = c.prepareStatement("SELECT pg_sleep(?)")) {
                    ps.setDouble(1, chaos.num("delay_s", 0.6));
                    ps.execute();
                }
            }
            T result;
            try (PreparedStatement ps = c.prepareStatement(sql)) {
                for (int i = 0; i < args.length; i++) ps.setObject(i + 1, args[i]);
                if (mapper == null) {
                    ps.execute();
                    result = null;
                } else {
                    try (ResultSet rs = ps.executeQuery()) {
                        result = rs.next() ? mapper.map(rs) : null;
                    }
                }
            }
            long ms = (System.nanoTime() - start) / 1_000_000;
            if (ms > SLOW_QUERY_MS) log.log("WARNING", "slow query", "duration_ms", ms, "sql", sql.split(" ")[0]);
            return result;
        }
    }

    private void maybeLeak() throws SQLException {
        if (!chaos.is("db_conn_leak")) return;
        Connection c = ds.getConnection();  // checked out and never returned
        if (!chaos.is("db_conn_leak")) {     // fault cleared while we waited
            c.close();
            return;
        }
        synchronized (chaos.leakedConns) {
            chaos.leakedConns.add(c);
        }
    }

    public int releaseLeaked() {
        int n = 0;
        synchronized (chaos.leakedConns) {
            for (Connection c : chaos.leakedConns) {
                try {
                    c.close();
                    n++;
                } catch (SQLException ignored) {
                    // best effort during "restart"
                }
            }
            chaos.leakedConns.clear();
        }
        return n;
    }

    HikariPoolMXBean pool() {
        return ds.getHikariPoolMXBean();
    }

    public int maxSize() {
        return ds.getMaximumPoolSize();
    }
}
