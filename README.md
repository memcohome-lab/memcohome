# memcohome｜记忆共生 · 数字家园

安卓软件名称是「记忆共生 开源版」。当前公开测试版本是 0.2.1。

第二版把聊天保存在用户自己的手机上：选择聊天软件，保存新回忆，再导出。不需要一台一直开着的电脑。从聊天软件读出新记录仍然需要 ROOT。

源代码按 [Apache License 2.0](LICENSE) 提供，说明见 [docs/开源许可证.md](docs/开源许可证.md)。本仓库的版本号只代表这个开源项目，不能用来判断 EVE 能不能读取。真实聊天只有在应用里确认后才会读取。

手机系统需要安卓 13 或更新。当前只适配 EVE 1.6.2、1.7.1、1.7.2 和 1.8.0。其他闭源聊天软件还要单独适配，软件里会显示暂不支持。自己的服务器真实部署，以及图片原件迁移，还没有完全验收。图片当时没有保存下来时，会说明缺失，不会另造一张图。

姐妹怎么点，看 [docs/姐妹自己怎么点.txt](docs/姐妹自己怎么点.txt)。第一次安装、以后更新、适配其他闭源软件，分别看这三份说明，一次只发一份给自己的 AI：

- [docs/给AI_首次安装与异常排查.txt](docs/给AI_首次安装与异常排查.txt)
- [docs/给AI_后续安全更新.txt](docs/给AI_后续安全更新.txt)
- [docs/给AI_适配其他闭源聊天APP.txt](docs/给AI_适配其他闭源聊天APP.txt)

以后的新版本都发在这个仓库的 Releases。有新签名安装包时，从那里下载。没有备份时不要卸载，也不要清除数据。手机上另一份也叫记忆共生的软件，不要卸载，也不要清除数据。

## 在这台电脑上先看到效果

```powershell
python -m unittest tests.test_v1 -v
python -m memory_symbiosis --data data
```

浏览器打开终端里打印的地址。测试用的是虚构聊天，不会读取真实记录。

服务器放到公网时，请在前面加 HTTPS 反向代理，并使用 `data/token.txt` 里的连接口令。说明见 [docs/服务器启动说明.md](docs/服务器启动说明.md)。

## 手机安装包

当前产品版本是 0.2.1，versionCode 是 14。公开测试版候选先不签名。待签名文件由 `python tools\build_apk.py --unsigned-candidate` 写到 `build/r25-public-beta/memory-symbiosis-0.2.1-unsigned.apk`。它使用正式包名 `org.memorysymbiosis.app`，桌面名称是「记忆共生 开源版」，不使用 QA 测试签名，也不使用已经暴露过的旧发行密钥。

`dist/memory-symbiosis-0.2.1.apk` 仍是更换前的旧签名，不能当作这次公开测试版。不要把它发到公开渠道。

密钥保管人在自己的电脑上按 [docs/更换发行密钥.md](docs/更换发行密钥.md) 生成新密钥并签名。新密钥、口令、命令输出都不要发给 AI，也不要放进仓库或压缩包。新签名不能直接覆盖旧签名的安装包。更换前要先导出并确认聊天和同步进度的完整备份。没有备份时不要卸载。手机上另一份也叫记忆共生的软件，不要卸载，也不要清除数据。

正式包不带虚构测试按钮，给普通用户安装。测试包用下面的第二条命令生成，文件名带 `-test`，只给开发者验收虚构聊天，不要放进公开压缩包。那份测试包与正式包签名相同，正式包可以覆盖它。界面审查用的内测包是另一条命令，包名是 `org.memorysymbiosis.uiexporttest`，不会覆盖正式开源版。应用已关闭 Android 自动备份。导出的备份含私人聊天。你自主决定是否向可信 AI 分享，分享前了解隐私与留存规则。请不要公开分享。

进度跟着服务器档案身份走，不跟着网址走。原服务器重启后继续增量。同一网址如果换成新的空档案，会重新完整保存。旧进度和旧档案都不删除。每次确认过的批次会留下回执。服务器如果恢复了更早的备份，下一次只补传缺的那一批。连接口令和聊天正文不会出现在档案身份接口里。

已用虚构聊天验证本机保存和增量。真实 EVE 聊天仍要在应用里确认后才读取。图片只有完整保存后才会显示。自己的服务器真实部署和图片原件迁移还没有完全验收。

重新打包：

```powershell
python tools\build_apk.py --unsigned-candidate
python tools\build_apk.py --review-sign
python tools\build_apk.py --r11-review
python tools\build_apk.py --r12-candidate
```

不带上述参数直接运行 `python tools\build_apk.py` 会停下。它不会使用或生成正式发行密钥，也不会写 `dist/memory-symbiosis-0.2.1.apk`。第一条生成待正式签名的公开测试版候选，不签名。审查包仍用各自的参数和一次性密钥，不写正式包。正式构建不编译 `android/test-only/`。测试包才会把虚构入口编进去。正式发行由密钥保管人在自己的电脑上运行 `tools/release_wizard.ps1`。说明见 `docs/更换发行密钥.md`。新签名不能直接覆盖旧安装包。更换前要先导出并确认聊天和同步进度的完整备份。没有备份时不要卸载。手机上另一份也叫记忆共生的软件，不要卸载，也不要清除数据。

Android 工具从 `ANDROID_SDK_ROOT`（或 `ANDROID_HOME`）和 `ANDROID_STUDIO_ROOT` 读取。也可以把本机目录写在用户主目录的 `.memory-symbiosis/toolchain.json`，键名是 `sdk` 和 `studio`。这个文件不要放进仓库。

## 给普通用户

把 [docs/把这份指南交给你的AI.md](docs/把这份指南交给你的AI.md) 发给自己的 AI，让它一步一步带你安装。
