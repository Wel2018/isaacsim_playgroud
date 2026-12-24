# -*- coding: utf-8 -*-
"""命令执行与机械臂运动规划共用的调参常量（关节速度估算、最短时长、夹持距离阈值）。"""

from __future__ import annotations

#: 关节空间最大角速度（rad/s，按五次多项式峰值速度计），据此拉长运动时间避免动作过快。
ARM_MAX_JOINT_SPEED_RAD_S = 1.0
#: 五次多项式（smootherstep）归一化峰值速度为 1.875 倍平均速度。
ARM_MOTION_PEAK_FACTOR = 1.875
#: 最短运动时长（秒），避免极小位移也产生过快补间。
ARM_MIN_MOTION_DURATION_S = 0.4
#: 工具中心距物体中心小于该阈值时视为夹持中，物体移动会让机械臂同步跟随。
ARM_GRASP_DISTANCE_M = 0.14
