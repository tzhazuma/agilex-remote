"""2D 关键点技能必须接受车头 BRIO（cam=4），person_3d 仍然只接受腕部相机。

用假帧，绝不去取真相机；pose runtime 在测试机上也可能不存在，所以只断言
「没有被相机白名单挡住」而不是断言成功。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import skills as SK  # noqa: E402
import skills_person as SP  # noqa: E402

FAKE_JPEG = b"\xff\xd8" + b"\x00" * 32


class CamWhitelistTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_frame = SK.get_frame
        self._orig_save = SK._save
        SK.get_frame = lambda cam: FAKE_JPEG
        SK._save = lambda d, name, data: os.path.join(d, name)

    def tearDown(self):
        SK.get_frame = self._orig_frame
        SK._save = self._orig_save

    def test_brio_is_accepted_by_person_pose(self):
        out = SP.skill_person_pose(self.tmp, {"cam": 4})
        self.assertNotIn("cam must be one of", str(out.get("error", "")))

    def test_brio_is_accepted_by_posture_eval(self):
        out = SP.skill_posture_eval(self.tmp, {"cam": 4})
        self.assertNotIn("cam must be one of", str(out.get("error", "")))

    def test_unknown_cam_is_refused(self):
        for skill in (SP.skill_person_pose, SP.skill_posture_eval):
            out = skill(self.tmp, {"cam": 9})
            self.assertFalse(out["ok"])
            self.assertIn("cam must be one of", str(out.get("error", "")))

    def test_person_3d_stays_wrist_only(self):
        out = SP.skill_person_3d(self.tmp, {"cam": 4})
        self.assertFalse(out["ok"])
        self.assertIn("only the wrist cameras", str(out.get("error", "")))


if __name__ == "__main__":
    unittest.main()
