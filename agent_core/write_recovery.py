"""练习写入目标的稳定身份；只用于关联真实故障与同目标成功回执。"""
import hashlib
import json


def practice_write_identity(args):
    # 原题是业务目标；评分依据可在写前校验失败后修正，不能因此永久留下旧错误。
    body = {'question': args.get('question', '')}
    fingerprint = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return {'operation_key': args.get('operation_key', ''),
            'mode': args.get('mode', 'standalone'), 'topic': args.get('topic', ''),
            'content_fingerprint': fingerprint}
