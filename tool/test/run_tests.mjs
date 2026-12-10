// Sequential because the Godot WS fixtures intentionally share a loopback port.
import { spawnSync } from 'node:child_process';
import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, resolve, join } from 'node:path';
import { fileURLToPath } from 'node:url';
const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const args = process.argv.slice(2);
for (let i = 0; i < args.length; i += 2) {
  if (!['--godot', '--python'].includes(args[i]) || !args[i + 1]) throw Error('Usage: --godot PATH --python PATH');
}
const options = Object.fromEntries(Array.from({ length: args.length / 2 }, (_, i) => [args[i * 2], args[i * 2 + 1]]));
const logs = join(root, 'build/test');
mkdirSync(logs, { recursive: true });
function run(name, command, params, marker) {
  const result = spawnSync(command, params, { cwd: root, encoding: 'utf8', timeout: 60000, windowsHide: true });
  const output = (result.stdout || '') + (result.stderr || '');
  writeFileSync(join(logs, name + '.log'), output);
  if (result.error || result.status !== 0 || /SCRIPT ERROR:|^ERROR:/m.test(output) || (marker && !output.includes(marker))) {
    throw Error(`${name} failed: ${result.error || output}`);
  }
  console.log(`PASS ${name}`);
}
for (const name of ['signaling_server', 'signaling_security', 'room_name', 'room_latency', 'turn_credentials']) {
  run(name, options['--godot'] || process.env.GODOT_BIN || 'godot',
    ['--headless', '--path', root, '--log-file', join(logs, name + '-engine.log'), '--script', `res://test/core/network/${name}_test.gd`], '0 failure(s)');
}
run('wss_gateway', options['--python'] || 'python', ['test/core/network/wss_gateway_test.py']);
run('server_config', options['--python'] || 'python', ['test/core/network/server_config_test.py'], 'SERVER_CONFIG_PASS');
console.log('SERVER_TESTS_PASS');
