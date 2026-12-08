// Shaped background traffic for the ML data generator (ml/generate.py).
// The generator passes a list of stages in STAGES (JSON: [{"target": rps, "duration": "10s"}, ...])
// so every episode gets its own traffic shape: a base rate, slow drift, random noise and sometimes a spike.
// No thresholds here: during a fault, failures are expected.
//   STAGES='[{"target":20,"duration":"30s"}]' k6 run load/k6_shape.js
import http from 'k6/http';

const ORDERS = __ENV.BASE_ORDERS || 'http://localhost:8002';
const USERS = __ENV.BASE_USERS || 'http://localhost:8001';
const PAYMENTS = __ENV.BASE_PAYMENTS || 'http://localhost:8003';
const STAGES = JSON.parse(__ENV.STAGES || '[{"target": 20, "duration": "60s"}]');

export const options = {
  discardResponseBodies: true,
  scenarios: {
    shop: {
      executor: 'ramping-arrival-rate',
      startRate: STAGES[0].target, timeUnit: '1s', preAllocatedVUs: 60, maxVUs: 300,
      stages: STAGES,
      gracefulStop: '0s',
    },
  },
};

const rnd = (n) => 1 + Math.floor(Math.random() * n);
const params = { timeout: '3s' };

export default function () {
  const r = Math.random();
  if (r < 0.45) {
    http.post(`${ORDERS}/orders`, JSON.stringify({ user_id: rnd(200), amount: 9.99 + rnd(100) }),
      { headers: { 'Content-Type': 'application/json' }, timeout: '3s' });
  } else if (r < 0.75) {
    http.get(`${ORDERS}/orders/${rnd(50)}`, params);
  } else if (r < 0.9) {
    http.get(`${USERS}/users/${rnd(200)}`, params);
  } else {
    http.get(`${PAYMENTS}/payments/${rnd(50)}`, params);
  }
}
