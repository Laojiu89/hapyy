// IP4P 定时探针: 每 5 分钟测一次节点,不通才刷新订阅(省电:正常时只测速不刷新)
// 节点信息与 token 由插件参数在本地填写,脚本不含个人信息
const args = typeof $argument !== 'undefined' && $argument ? $argument : {};
const nodeName = args.node_name || '';
const subName = args.sub_name || '';
const token = args.token || '';
const notify = args.notify !== false && args.notify !== 'false';
function mcp(name, arguments_, cb) {
  const body = JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/call',
    params: { name: name, arguments: arguments_ } });
  $httpClient.post({ url: 'http://127.0.0.1:9270/mcp',
    headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token,
      'Host': '127.0.0.1:9270' },
    body: body }, cb);
}
try {
  mcp('loon_benchmark_node', { node: nodeName }, (err, resp, data) => {
    let ok = false;
    try {
      const d = JSON.parse(data);
      const sc = d.result && d.result.structuredContent;
      ok = !!(sc && sc.result === 'success');
    } catch (e) {}
    if (ok) { $done(); return; }
    const last = parseInt($persistentStore.read('ip4p_last_refresh') || '0', 10);
    if (Date.now() - last < 10 * 60 * 1000) { $done(); return; }
    $persistentStore.write(String(Date.now()), 'ip4p_last_refresh');
    mcp('loon_node_subscription_refresh', { name: subName }, (err2) => {
      if (notify) $notification.post('IP4P 节点探针', '节点不通,已刷新订阅: ' + subName,
        err2 ? String(err2) : '刷新完成');
      $done();
    });
  });
} catch (e) { $done(); }
