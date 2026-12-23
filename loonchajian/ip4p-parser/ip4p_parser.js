// IP4P 节点解析器: 从 IP4P AAAA 记录解出 IP+端口拼 vmess 节点,
// 如填了 sub_url,再拉取订阅内容合并其中的其他节点(如 IPv6 节点)
// 所有节点信息由插件参数在本地填写,脚本不含任何个人信息
const args = typeof $argument !== 'undefined' && $argument ? $argument : {};
const domain = args.domain || '';
const uuid = args.uuid || '';
const name = args.node_name || 'Home';
const host = args.host || '';
const path = args.path || '/';
const subUrl = args.sub_url || '';
function nodeLine(ip, port) {
  return name + ' = vmess,' + ip + ',' + port + ',none,"' + uuid +
    '",transport=ws,alterId=0,path=' + path + ',host=' + host + ',over-tls=false,udp=true';
}
function extraNodes(content) {
  let text = String(content || '').trim();
  if (!text) return [];
  if (!text.includes('=') && /^[A-Za-z0-9+/=\s]+$/.test(text)) {
    try { text = atob(text.replace(/\s/g, '')); } catch (e) {}
  }
  return text.split(/\r?\n/).map(s => s.trim())
    .filter(s => s.includes(' = ') && !s.startsWith(name + ' ='));
}
function finish(line) {
  if (!subUrl) { $done(line); return; }
  try {
    $httpClient.get({ url: subUrl, timeout: 15 }, (err, resp, data) => {
      const extra = err ? [] : extraNodes(data);
      $done([line].concat(extra).join('\n'));
    });
  } catch (e) { $done(line); }
}
try {
  $dns.query({ domain: domain, type: 'AAAA' }, (err, records) => {
    let ip = domain, port = 0;
    try {
      for (const a of (records.answers || [])) {
        const raw = String(a.value);
        if (!raw.startsWith('2001')) continue;
        const parts = raw.replace('::', ':0:0:0:0:').split(':');
        port = parseInt(parts[5] || '0', 16);
        const hi = parseInt(parts[6] || '0', 16), lo = parseInt(parts[7] || '0', 16);
        ip = (hi >> 8) + '.' + (hi & 255) + '.' + (lo >> 8) + '.' + (lo & 255);
      }
    } catch (e) {}
    finish(nodeLine(ip, port));
  });
} catch (e) { finish(nodeLine(domain, 0)); }
