# 真机源码快照

本分支的软件源码取自真机 test2 的提交 `7ca2c6fe05c3875d06c9023b1664879402282769`。

为避免携带超出 GitHub 普通 Git 文件大小限制的备份历史，此快照以 GitHub 已有真机集成提交 `5390fb7a0b861eb11ba586a285d65cc34c7bce08` 为父提交，使用新的提交号。它不改写真机 test2 或 main 的历史。

发布时排除 `repair_backups/`、`MRS_VR/.runtime/`、`MRS_VR/webxr/out/`、`openflex_models/`，以及 VLA 相机目录下的三份机器配置 `cameras_config.yaml`、`cameras_config_30fps.yaml`、`cameras_config_arena_30fps.yaml`。这些文件仍保留在真机原版本中；机器配置应参照仓库示例在本机准备。

`MRS_VR/webxr/src/`、`MRS_VR/config/`、`MRS_VR/server/`、`MRS_VR/video/` 与来源提交逐文件相同。前端发布文件需要从源码重新构建。后续尚未提交的 S1–S3、XR 计时和临时纹理对照代码不包含在此快照中。
