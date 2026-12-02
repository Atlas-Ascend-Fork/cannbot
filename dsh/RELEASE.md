# 发行 CANNBot工作台

## 下载入口

在 GitCode 发行版上传 Windows、Linux 和 macOS 安装包，社区主页「整包安装」链接到对应附件。三个安装包共用 `master` 分支的 [发布清单](https://raw.gitcode.com/cann/cannbot/raw/master/dsh/release/manifest.json)。Windows 缺少 DeepSeek Harness 时从官方地址下载安装。

## 协议与声明

官网和 Windows、Linux、macOS 安装器共用 `.gitcode/portal/legal/` 下的三份 Markdown 原文。

| 文档 | 官网与安装器原文 |
| --- | --- |
| 用户协议 | [terms.md](../.gitcode/portal/legal/terms.md) |
| 隐私政策 | [privacy.md](../.gitcode/portal/legal/privacy.md) |
| 开源软件声明 | [opensource.md](../.gitcode/portal/legal/opensource.md) |

更新上述原文后，在 [协议版本](tools/legal-manifest.json) 中登记版本，并运行 `npm run release:feed` 更新发布清单。开源软件声明保留 CANN-2.0 和随包第三方软件的完整许可文本。

发布新协议后，已发布的 Windows EXE 联网运行即可读取新版。官网协议获取失败时，安装停止，可重试或退出。安装完成后，用户可在安装目录的 `CANNBot/legal/` 中查阅本次确认的两份协议、许可证、第三方声明以及记录版本号和生效日期的 `version.json`。

## 构建安装器

从本目录运行。Windows EXE 在 Windows 构建，macOS PKG 在 macOS 构建。安装器输出到 `dist/`。

```sh
npm run package:windows
npm run package:linux
npm run package:macos
```

三个交付文件分别是 `CANNBot-Setup.exe`、`CANNBot-Setup.sh` 和 `CANNBot-Setup.pkg`。

## 更新插件

1. 同步更新 `package.json`、`packages/short/package.json`、`packages/short-server/package.json` 的版本，以及两个短包对插件本体的精确版本依赖。
2. 运行 `npm run pack:plugin`、`node tools/package.mjs --short` 和 `node tools/package.mjs --short-server`。在 `dist/` 中取本次生成的四个归档。
3. 用 `npm publish <归档路径> --access public --tag next` 先发布两个 `@cannbot-plugin/` 插件本体，再发布 `cannbot-dsh` 和 `cannbot-dsh-server` 短包。
4. 确认四个固定版本均可下载后，运行 `npm run release:feed`。将生成的 `release/manifest.json` 通过 PR 合入 `master`，现有安装器就会从 npm 下载指定版本。安装验证完成后可单独切换 npm 的 `latest` 标签。

客户端在用户点击更新后安装。下次连接 SSH 时，使用当前客户端自带的 Linux 服务器版。兼容的历史 npm 包入口仍可单独使用。

## 品牌与许可证

CANNBot 使用自有标识。客户端的返回入口使用通用左箭头和“返回原生工作台”。软件来源、版本要求和条款可使用 DSH 名称。保留仓库原有 CANN-2.0 许可证和完整第三方声明。
