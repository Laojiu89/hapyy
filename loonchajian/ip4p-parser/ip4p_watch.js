// IP4P 定时探针: 每 5 分钟查一次,端口变动或节点不通就自动刷新订阅,不通知
// 节点信息与 token 由插件参数在本地填写,脚本不含个人信息
const args = typeof $argument !== 'undefined' && $argument ? $argument : {};
const domain = args.domain || '';
const nodeName = args.node_name || '';
const subName = args.sub_name || '';
const token = args.token || '';
function mcp(name, arguments_, cb) {
  const body = JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/call',
    params: { name: name, arguments: arguments_ } });
  $httpClient.post({ url: 'http://127.0.0.1:9270/mcp', timeout: 15000,
    headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token,
      'Host': '127.0.0.1:9270' },
    body: body }, cb);
}
function refresh() {
  const last = parseInt($persistentStore.read('ip4p_last_refresh') || '0', 10);
  if (Date.now() - last < 10 * 60 * 1000) { $done(); return; }
  $persistentStore.write(String(Date.now()), 'ip4p_last_refresh');
  mcp('loon_node_subscription_refresh', { name: subName }, () => $done());
}
function checkNode() {
  mcp('loon_benchmark_node', { node: nodeName }, (err, resp, data) => {
    let ok = false;
    try {
      const sc = JSON.parse(data).result.structuredContent;
      ok = !!(sc && sc.result === 'success');
    } catch (e) {}
    if (ok) $done(); else refresh();
  });
}
try {
  // 先查 IP4P 最新地址,变了直接刷新;没变再测节点通不通
  $httpClient.get({ url: 'https://dns.alidns.com/resolve?name=' + domain + '&type=AAAA', timeout: 10000 },
    (err, resp, data) => {
      try {
        const d = JSON.parse(data);
        for (const a of (d.Answer || [])) {
          if (!String(a.data).startsWith('2001')) continue;
          const prev = $persistentStore.read('ip4p_last_record') || '';
          $persistentStore.write(String(a.data), 'ip4p_last_record');
          if (prev && prev !== String(a.data)) { refresh(); return; }
        }
      } catch (e) {}
      checkNode();
    });
} catch (e) { $done(); }
