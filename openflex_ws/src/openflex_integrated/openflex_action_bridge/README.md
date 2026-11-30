# 头部预定义动作 bridge

供独立 Pipecat 语音应用使用的 ROS 2 Humble 包。只实现点头、摇头、头部回正和取消当前头部动作，不控制手臂、底盘或系统进程。仅使用当前 ROS 控制器，不读取旧语音脚本或动作库。

启动本体并确认头部标定后，先通过控制台释放 VR/VLA 等头部命令发布者。bridge 要求新鲜关节状态和激活的头部控制器。头部关节滑块面板只在手动目标变化时发送命令，可保持开启；其他头部命令发布者仍会导致拒绝执行。此检查不提供手动面板与语音的互斥机制，执行语音动作时不要同时拖动头部滑块或点击面板的运动按钮。

语音客户端在每次请求前查询 `/status`，未就绪则不提交动作，并根据返回建议提醒用户在机器人控制台检查全部状态、启动整机控制或释放控制权。bridge 接收动作后仍重新检查。依据实际 ROS 控制与反馈判断，不要求控制台窗口一定开着，也不会自动启动控制。

在主仓 ROS 工作空间中：

```bash
colcon build --packages-select openflex_action_bridge
source install/setup.bash
mkdir -p "$XDG_RUNTIME_DIR/mrs-head-actions"
chmod 700 "$XDG_RUNTIME_DIR/mrs-head-actions"
ros2 run openflex_action_bridge head_actions --ros-args \
  -p socket_path:="$XDG_RUNTIME_DIR/mrs-head-actions/bridge.sock"
```

`XDG_RUNTIME_DIR` 需已由当前登录会话设置；也可在本机配置中选择自己拥有的私有目录。语音与 bridge 使用同一用户和 socket 路径。本体与 bridge 必须使用相同 ROS domain。示例参数文件在 `config/`，实际参数文件不提交。

接口是 Unix socket 上的 HTTP JSON：GET `/status` 只读；POST `/actions` 接收 `request_id` 与 `gesture` (`nod`/`shake`/`home`)，阻塞返回终态；POST `/cancel` 的 `request_id` 为字符串或 null（当前动作）。不开放 TCP 端口。成功返回前验证末端关节位置与停稳；取消也等待保持反馈。最近 32 个请求标识在进程内去重，进程重启后不保留。调用方结果未知时不得重新提交动作。

默认点头幅度 0.10 rad，摇头幅度 0.15 rad，速度上限 0.45 rad/s。点头为两次完整下压/回位，摇头为左右摆动后收窄一拍再回中；两者均从当前姿态平滑开始并返回起始姿态，回正到关节零位。零位方向、幅度、速度和跟随误差必须在用户安排的现场测试中验收。

位置控制器不提供轨迹取消语义，因此取消通过保持当前测量位置实现。失去状态、控制器或独占控制权时停止下发并返回失败，不能保证本体已经停止；语音停止不是整机急停。发现异常时应使用控制台处理。

不自动启动、不主动动作、不改变控制器配置。启动时 socket 已存在会拒绝；确认旧进程已退出后再由操作者清理遗留 socket。首次实机验收前只做隔离模拟接口验证。
