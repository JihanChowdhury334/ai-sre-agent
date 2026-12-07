// k6 load test for the shop. Steady mixed traffic, then a spike; fails if SLOs are broken.
//   docker compose --profile load run --rm k6
//   k6 run load/k6.js            (against localhost)
import http from 'k6/http';
import { check } from 'k6';

const ORDERS = __ENV.BASE_ORDERS || 'http://localhost:8002';
const USERS = __ENV.BASE_USERS || 'http://localhost:8001';
const PAYMENTS = __ENV.BASE_PAYMENTS || 'http://localhost:8003';

export const options = {
  scenarios: {
    shop: {
      executor: 'ramping-arrival-rate',
      startRate: 5, timeUnit: '1s', preAllocatedVUs: 50, maxVUs: 200,
      stages: [
        { target: 20, duration: '30s' },   // ramp up
        { target: 20, duration: '1m' },    // steady
        { target: 60, duration: '20s' },   // spike
        { target: 20, duration: '30s' },   // recover
      ],
    },
  },
  thresholds: {
    'http_req_failed': ['rate<0.01'],
    'http_req_duration{kind:checkout}': ['p(95)<300'],
    'http_req_duration{kind:read}': ['p(95)<100'],
  },
};

const rnd = (n) => 1 + Math.floor(Math.random() * n);

export default function () {
  const r = Math.random();
  if (r < 0.45) {
    const res = http.post(`${ORDERS}/orders`, JSON.stringify({ user_id: rnd(200), amount: 9.99 + rnd(100) }),
      { headers: { 'Content-Type': 'application/json' }, tags: { kind: 'checkout' } });
    check(res, { 'order created': (x) => x.status === 201 });
  } else if (r < 0.75) {
    const res = http.get(`${ORDERS}/orders/${rnd(50)}`, { tags: { kind: 'read' }, responseCallback: http.expectedStatuses(200, 404) });
    check(res, { 'order read': (x) => x.status === 200 || x.status === 404 });
  } else if (r < 0.9) {
    check(http.get(`${USERS}/users/${rnd(200)}`, { tags: { kind: 'read' } }), { 'user read': (x) => x.status === 200 });
  } else {
    const res = http.get(`${PAYMENTS}/payments/${rnd(50)}`, { tags: { kind: 'read' }, responseCallback: http.expectedStatuses(200, 404) });
    check(res, { 'payment read': (x) => x.status === 200 || x.status === 404 });
  }
}
