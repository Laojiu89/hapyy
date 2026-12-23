// IP4P 端口变化检测: 查 IP4P 记录,端口/IP 变了才刷新订阅
// 节点信息与 token 由插件参数在本地填写,脚本不含个人信息
const args = typeof $argument !== 'undefined' && $argument ? $argument : {};
const domain = args.domain || '';
const subName = args.sub_name || '';
const token = args.token || '';
const notify = args.notify !== false && args.notify !== 'false';
function done() { $done(); }
function refresh(cur) {
  const body = JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/call',
    params: { name: 'loon_node_subscription_refresh', arguments: { name: subName } } });
  $httpClient.post({ url: 'http://127.0.0.1:9270/mcp',
    headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token },
    body: body }, (err, resp, data) => {
    $persistentStore.write(cur, 'ip4p_last');
    if (notify) $notification.post('IP4P 端口变化', '已刷新订阅: ' + subName, err ? String(err) : '新端口已生效');
    done();
  });
}
try {
  $dns.query({ domain: domain, type: 'AAAA' }, (err, records) => {
    let cur = '';
    try {
      for (const a of (records.answers || [])) {
        const raw = String(a.value);
        if (!raw.startsWith('2001')) continue;
        const parts = raw.replace('::', ':0:0:0:0:').split(':');
        const port = parseInt(parts[5] || '0', 16);
        const hi = parseInt(parts[6] || '0', 16), lo = parseInt(parts[7] || '0', 16);
        cur = (hi >> 8) + '.' + (hi & 255) + '.' + (lo >> 8) + '.' + (lo & 255) + ':' + port;
      }
    } catch (e) {}
    if (!cur) { done(); return; }
    const last = $persistentStore.read('ip4p_last');
    if (!last) { $persistentStore.write(cur, 'ip4p_last'); done(); return; }
    if (last !== cur) refresh(cur); else done();
  });
} catch (e) { done(); }
