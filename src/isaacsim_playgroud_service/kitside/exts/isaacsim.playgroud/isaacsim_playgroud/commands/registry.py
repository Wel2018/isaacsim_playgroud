# -*- coding: utf-8 -*-

"""命令 ``kind`` → 处理器方法名的全局注册表。

``CommandDispatcherMixin`` 按 ``CommandContext.kind`` 在此查出方法名字符串，再用
``getattr(self, name)`` 调用已由 ``AllCommandsMixin`` 组合进
``SessionStageController`` 的对应 Mixin 方法。新增原子命令时必须在此登记一行
``"<域>.<动作>": "_cmd_<域>_<动作>"``，否则分发器抛 ``unknown_command_kind``。

注意这是 Kit 扩展端的分发表，与后端 ``domain/commands/catalog.py`` 的命令目录/
种子校验是相互独立的两层，新增命令时两处都要有。
"""

from __future__ import annotations

COMMAND_HANDLERS: dict[str, str] = {
    "arm.approach_object": "_cmd_arm_approach_object",
    "arm.home": "_cmd_arm_home",
    "arm.move_by": "_cmd_arm_move_by",
    "arm.move_joints": "_cmd_arm_move_joints",
    "arm.move_pose": "_cmd_arm_move_pose",
    "arm.set_gripper": "_cmd_arm_set_gripper",
    "arm.stop": "_cmd_arm_stop",
    "camera.capture": "_cmd_camera_capture",
    "camera.configure": "_cmd_camera_configure",
    "object.drop": "_cmd_object_drop",
    "object.get_pose": "_cmd_object_get_pose",
    "object.move": "_cmd_object_move",
    "object.move_by": "_cmd_object_move_by",
    "object.reset_pose": "_cmd_object_reset_pose",
    "robot.get_state": "_cmd_robot_get_state",
    "scene.get_state": "_cmd_scene_get_state",
    "sensor.read": "_cmd_sensor_read",
    "world.load_scene": "_cmd_world_load_scene",
    "world.pause": "_cmd_world_pause",
    "world.reset": "_cmd_world_reset",
    "world.resume": "_cmd_world_resume",
    "world.step": "_cmd_world_step",
}
