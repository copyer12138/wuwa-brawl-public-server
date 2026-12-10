// Real Chromium WebRTC over an explicitly configured TURN service.
// This isolates infrastructure; it is not a full Godot/Toy game acceptance test.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const { chromium } = require('playwright');

(async () => {
  const file = process.argv[2];
  if (!file) throw Error('Usage: node turn_relay_browser_test.cjs PRIVATE_CONFIG.json');
  const config = JSON.parse(fs.readFileSync(file, 'utf8'));
  assert(config.expires > Date.now() / 1000, 'Test credentials must still be valid');
  assert(Array.isArray(config.iceServers) && config.iceServers.length > 0);
  const transport = process.argv[3];
  if (transport) {
    assert(['udp', 'tcp', 'tls'].includes(transport), 'Optional transport must be udp, tcp or tls');
    config.iceServers = config.iceServers.map(server => ({ ...server,
      urls: [].concat(server.urls).filter(url => transport === 'tls' ? url.startsWith('turns:') :
        url.startsWith('turn:') && url.endsWith('transport=' + transport)) })).filter(server => server.urls.length);
    assert(config.iceServers.length > 0, 'No URL for requested transport');
  }
  const server = http.createServer((_request, response) => {
    response.writeHead(200, { 'Content-Type': 'text/html' }).end('<!doctype html><title>TURN transport probe</title>');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await chromium.launch({ headless: true, executablePath: process.env.WUWA_TEST_BROWSER });
    const page = await browser.newPage();
    await page.goto(`http://127.0.0.1:${server.address().port}`);
    const result = await page.evaluate(async iceServers => {
      const peers = [new RTCPeerConnection({ iceServers, iceTransportPolicy: 'relay' }),
        new RTCPeerConnection({ iceServers, iceTransportPolicy: 'relay' })];
      const wait = (test, label, ms = 15000) => new Promise((resolve, reject) => {
        const end = performance.now() + ms;
        const timer = setInterval(() => {
          if (test()) { clearInterval(timer); resolve(); }
          else if (performance.now() > end) { clearInterval(timer); reject(Error('Timed out: ' + label)); }
        }, 20);
      });
      try {
        const channel = peers[0].createDataChannel('wuwa-turn-probe');
        let receiver;
        peers[1].ondatachannel = event => {
          receiver = event.channel;
          receiver.onmessage = message => receiver.send(message.data);
        };
        await peers[0].setLocalDescription(await peers[0].createOffer());
        await wait(() => peers[0].iceGatheringState === 'complete', 'host relay gathering');
        await peers[1].setRemoteDescription(peers[0].localDescription);
        await peers[1].setLocalDescription(await peers[1].createAnswer());
        await wait(() => peers[1].iceGatheringState === 'complete', 'guest relay gathering');
        await peers[0].setRemoteDescription(peers[1].localDescription);
        await wait(() => channel.readyState === 'open' && receiver?.readyState === 'open', 'relay data channel');
        const samples = [];
        for (let i = 0; i < 5; i++) {
          const payload = `probe-${i}`;
          let received = '';
          channel.onmessage = message => { received = message.data; };
          const start = performance.now();
          channel.send(payload);
          await wait(() => received === payload, 'echo');
          samples.push(performance.now() - start);
        }
        const selected = [];
        for (const peer of peers) {
          const stats = await peer.getStats();
          const transport = [...stats.values()].find(value => value.type === 'transport' && value.selectedCandidatePairId);
          const pair = stats.get(transport?.selectedCandidatePairId);
          selected.push({ state: pair?.state, local: stats.get(pair?.localCandidateId)?.candidateType,
            remote: stats.get(pair?.remoteCandidateId)?.candidateType });
        }
        return { selected, echoes: samples.length };
      } finally { peers.forEach(peer => peer.close()); }
    }, config.iceServers);
    assert.equal(result.echoes, 5);
    for (const pair of result.selected) assert.deepEqual(pair, { state: 'succeeded', local: 'relay', remote: 'relay' });
    // Never log credentials, SDP, addresses or the entire getStats result.
    console.log(`TURN_BROWSER_PASS (${transport || 'auto'}): two real peers, relay/relay on both, 5 round trips`);
  } finally {
    if (browser) await browser.close();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
