# 百度网盘 Loon 插件

过滤百度网盘广告，解锁部分 SVIP 功能。

- 插件：`BaiduNetdisk.plugin`（在 Loon 里添加此插件地址即可）
- 去广告脚本：`bdpan.ads.js`（V1.0.5）
- SVIP 解锁脚本：`bdpan.unlock.js`（V1.0.2）
- 会员权益脚本：`bdcloud.js`（SVIP10 会员状态）

## 安装

在 Loon → 插件 → 右上角 `+` → 输入插件地址：

```
https://raw.githubusercontent.com/Laojiu89/hapyy/main/baiduchajian/BaiduNetdisk.plugin
```

## 内容

- `[Rewrite]` 26 条规则：去广告拦截 12 条（经典写法）+ 新语法规则 14 条
- `[Script]` 6 个脚本：去广告 3 个、SVIP 解锁 2 个、会员权益 1 个
- `[mitm]` hostname：pan.baidu.com, afd.baidu.com

## 来源

- 原插件主页：https://pan.baidu.com/
- 作者：loon
- 原脚本：https://pan.baidu.com/

## 注意

- 最低 Loon 版本：3.5.3(1014)
- 需开启 MitM（hostname：pan.baidu.com, afd.baidu.com）
