// 回家节点解析器: 从 IP4P AAAA 记录解出 IP+端口,拼 vmess 节点行
const args = typeof $argument !== 'undefined' && $argument ? $argument : {};
const domain = args.domain || 'wun.laojiu89.cn';
const uuid = args.uuid || '';
const name = args.node_name || 'Ipv4家里';
function build(ip, port) {
  $done(name + ' = vmess,' + ip + ',' + port + ',none,"' + uuid +
    '",transport=ws,alterId=0,path=/,host=www.baidu.com,over-tls=false,udp=true');
}
try {
  $dns.query({ domain: domain, type: 'AAAA' }, (err, records) => {
    let ip = domain, port = 24580;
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
    build(ip, port);
  });
} catch (e) { build(domain, 24580); }
