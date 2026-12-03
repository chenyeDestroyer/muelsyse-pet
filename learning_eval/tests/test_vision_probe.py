"""验证视觉模型参数仅应用到匹配的服务。"""
import unittest

from companion_harness.formula_tools import vision_call_options


class VisionOptionsTests(unittest.TestCase):
    def test_deepseek_transcription_profile_does_not_leak_to_other_providers(self):
        options=vision_call_options('deepseek-flash','https://api.deepseek.com')
        self.assertEqual(options['extra_body']['thinking']['type'],'disabled')
        self.assertEqual(options['timeout'],90)
        self.assertEqual(options['response_format']['type'],'json_object')
        self.assertEqual(vision_call_options('deepseek-flash','https://api.deepseek.com.example.org'),{})
        self.assertEqual(vision_call_options('other-vision','https://api.deepseek.com'),{})

if __name__=='__main__':unittest.main()
