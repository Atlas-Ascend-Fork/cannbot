# 在 Windows 上安装 CANNBot工作台

1. 打开 [CANNBot 官网](https://gitcode.com/org/cann/cannbot/)，在「本地部署」中选择「整包安装」，点击「Windows 版」下的「x64」下载安装包。
2. 双击下载的 `.exe` 文件，阅读协议并勾选同意。
3. 在「安装位置」页面，根据本机是否已安装 DeepSeek Harness（DSH）选择相应操作。
   - **首次安装 DSH** 时，选择空文件夹或输入新路径，点击「继续下载」。
   - **已安装 DSH** 时，勾选「我同意在现有 DeepSeek Harness 中安装 CANNBot工作台插件」，点击「开始安装」。
4. 安装完成后，从桌面快捷方式或开始菜单打开 CANNBot工作台。首次使用时，按界面提示配置模型账号。

安装依赖时，安装程序优先使用本机 `PATH` 中的 npm。如果没有可用的 npm，安装程序会使用运行环境自带的 npm 或自动下载 npm。
