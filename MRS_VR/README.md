# MRS_VR 真机部署快照

此目录保存机器人当前部署的 WebXR Python 后端、视频协议和已构建网页。

- `server/`：HTTPS/WSS、输入转换、ROS 关节反馈与桌面采集接口。
- `video/`：OAR3 H.264 重组与浏览器视频转发。
- `webxr/out/`：真机当前静态前端；没有原始 TS/TSX、package.json 或锁文件。
- `.runtime/start-webxr.sh`：现用启动器源码，供 GUI 直接调用。
- `requirements.txt`：部署时的直接 Python 依赖版本。

启动器使用相邻 `openflex_ws/install/setup.bash`，网页虚拟环境位于 `.venv/`。
TLS 证书和私钥需在机器运行目录单独准备，启动器使用
`.runtime/robot-cert.pem` 与 `.runtime/robot-key.pem`；它们不在 Git 中。
ROS_DOMAIN_ID 应与本体、桌面 GUI 一致，由部署环境设置。

此提交是已部署版本的保存，不修改控制策略或既有功能逻辑。
源码中原有机器路径/网段按运行版本保留，迁移到其他机器时需按实际配置适配。
模型权重、数据集、构建目录、虚拟环境、日志和机器证书不属于该快照。
