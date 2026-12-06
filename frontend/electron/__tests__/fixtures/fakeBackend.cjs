'use strict';
/**
 * Stand-in for electron/python/run_backend.py used by the supervisor tests.
 * Speaks the same stdin/stdout control protocol (status / shutdown / cancel_shutdown,
 * running -> draining -> stopping) and serves GET / and GET /health on
 * 127.0.0.1:$TASKPILOT_BACKEND_PORT. It never touches files.
 *
 * FAKE_MODE:
 *   normal          serve, answer control commands, drain then exit on shutdown/stdin EOF
 *   delay           like normal, but starts listening after FAKE_DELAY_MS
 *   crash           exit(3) immediately
 *   bindfail        print a Windows "address in use" error and exit(1)
 *   unhealthy       serve, but /health answers 500
 *   ignoreShutdown  acknowledge shutdown (state draining) but never exit
 *   noStatus        never answer control commands
 *   noAck           answer status, ignore shutdown
 *   badStatus       answer status without active_requests (malformed)
 * FAKE_JOBS        number of active jobs reported (default 0)
 * FAKE_REQUESTS    number of active state-changing requests reported (default 0)
 * FAKE_JOB_MS      after shutdown, the work takes this long to finish before exit
 */
const http = require('node:http');
const readline = require('node:readline');

const PREFIX = '@@TASKPILOT_CONTROL@@';
const mode = process.env.FAKE_MODE || 'normal';
const port = Number(process.env.TASKPILOT_BACKEND_PORT);
let jobs = Number(process.env.FAKE_JOBS || 0);
let requests = Number(process.env.FAKE_REQUESTS || 0);
const jobMs = Number(process.env.FAKE_JOB_MS || 0);
let state = 'running';
let final = false;
let drainTimer = null;

const emit = (msg) => process.stdout.write(`${PREFIX} ${JSON.stringify(msg)}\n`);
const activity = () => ({ state, active_jobs: jobs, active_requests: requests, kinds: jobs ? ['execution'] : [] });

if (mode === 'crash') {
  console.error('fatal: backend import failed');
  process.exit(3);
}
if (mode === 'bindfail') {
  console.error('ERROR:    [Errno 10048] error while attempting to bind on address (127.0.0.1)');
  process.exit(1);
}

const server = http.createServer((req, res) => {
  res.setHeader('Content-Type', 'application/json');
  if (req.url === '/') return res.end(JSON.stringify({ message: 'TaskPilot backend is running!' }));
  if (req.url === '/health') {
    if (mode === 'unhealthy') {
      res.statusCode = 500;
      return res.end('{}');
    }
    return res.end(JSON.stringify({ status: 'healthy' }));
  }
  res.statusCode = 404;
  res.end('{}');
});

function beginDrain(isFinal) {
  if (isFinal) final = true;
  if (state === 'running') state = 'draining';
  if (mode === 'ignoreShutdown' || drainTimer) return;
  drainTimer = setTimeout(() => {
    if (state !== 'draining') return;
    jobs = 0;
    requests = 0;
    state = 'stopping';
    emit({ type: 'stopping' });
    server.close();
    server.closeAllConnections?.();
    emit({ type: 'exited' });
    process.exit(0);
  }, jobMs);
}

readline.createInterface({ input: process.stdin }).on('line', (line) => {
  if (mode === 'noStatus') return;
  const [command, id = ''] = line.trim().split(' ');
  if (command === 'status') {
    if (mode === 'badStatus') emit({ type: 'status', id, active_jobs: 0, state });
    else emit({ type: 'status', id, ...activity() });
  } else if (command === 'shutdown') {
    if (mode === 'noAck') return;
    beginDrain(false);
    emit({ type: 'shutdown_ack', id, ...activity() });
  } else if (command === 'cancel_shutdown') {
    const ok = state === 'draining' && !final;
    if (ok) {
      state = 'running';
      clearTimeout(drainTimer);
      drainTimer = null;
    }
    emit({ type: 'cancel_shutdown', id, ok, ...activity() });
  }
});
process.stdin.on('end', () => beginDrain(true));

console.log('INFO:     fake backend booting');
setTimeout(
  () => server.listen(port, '127.0.0.1', () => console.log(`INFO:     listening on 127.0.0.1:${port}`)),
  mode === 'delay' ? Number(process.env.FAKE_DELAY_MS || 500) : 0,
);
