const line = 'Ipv4家里 = ss, example.com, 1234, encrypt-method=aes-128-gcm, password=test';
try { console.log('[home-parser] env=' + JSON.stringify($environment)); } catch(e) {}
$done({ content: line });
