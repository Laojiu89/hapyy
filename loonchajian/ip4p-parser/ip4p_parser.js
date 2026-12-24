// IP4P 节点解析器: 从 IP4P AAAA 记录解出 IP+端口,按所选协议拼节点行
// 所有节点信息由插件参数在本地填写,脚本不含任何个人信息
const args = typeof $argument !== 'undefined' && $argument ? $argument : {};
const domain = args.domain || '';
const secret = args.uuid || '';
const name = args.node_name || 'Home';
const host = args.host || '';
const path = args.path || '/';
const protocol = String(args.protocol || 'vmess').toLowerCase();
const tls = args.tls === true || args.tls === 'true';
function nodeLine(ip, port) {
  if (protocol === 'vless') {
    return name + ' = vless,' + ip + ',' + port + ',"' + secret +
      '",transport=ws,path=' + path + ',host=' + host + ',over-tls=' + tls + ',udp=true';
  }
  if (protocol === 'ss' || protocol === 'shadowsocks') {
    return name + ' = shadowsocks,' + ip + ',' + port + ',aes-128-gcm,"' + secret + '",udp=true';
  }
  if (protocol === 'trojan') {
    return name + ' = trojan,' + ip + ',' + port + ',"' + secret +
      '",transport=ws,path=' + path + ',host=' + host + ',over-tls=true,udp=true';
  }
  return name + ' = vmess,' + ip + ',' + port + ',none,"' + secret +
    '",transport=ws,alterId=0,path=' + path + ',host=' + host + ',over-tls=' + tls + ',udp=true';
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
    $done(nodeLine(ip, port));
  });
} catch (e) { $done(nodeLine(domain, 0)); }
