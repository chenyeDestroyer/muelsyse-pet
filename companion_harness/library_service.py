"""现有工作台的共用资料操作；从可信会话绑定用户/项目，不接收磁盘目录。"""
import asyncio
import base64
from threading import Thread


def library_action(service, workspace, data):
    library = workspace.library
    action = data['action']
    identifier = data.get('id', '')
    if action == 'library_upload':
        return library.upload(data['name'], base64.b64decode(data['content_base64'], validate=True))
    if action == 'library_reference':
        return library.reference(workspace.project_id, identifier, data.get('selected'))
    if action == 'library_read':
        return library.read(identifier, int(data.get('start', 0)))
    if action == 'library_archive':
        return library.archive(identifier)
    if action == 'library_prepare':
        item = library.material(identifier)
        if item['format'] != 'pdf':
            raise ValueError('只有PDF需要单独执行解析入库')
        key = (str(library.root), identifier)
        with service.lock:
            if service.library_jobs.get(key, {}).get('status') == 'running':
                return {'accepted': True, 'status': 'running', 'material_id': identifier}
            job = {'status': 'running'}
            service.library_jobs[key] = job

            def run():
                from agent_core.model_lifecycle import model_client_scope
                async def prepare():
                    async with model_client_scope():
                        return await asyncio.to_thread(library.prepare, identifier)
                try:
                    asyncio.run(prepare())
                except BaseException as error:
                    with service.lock:
                        job.update(status='failed', error_type=type(error).__name__)
                else:
                    with service.lock:
                        job.update(status='completed')

            try:
                Thread(target=run, name='shared-library-import', daemon=True).start()
            except BaseException:
                service.library_jobs.pop(key, None)
                raise
        return {'accepted': True, 'status': 'running', 'material_id': identifier}
    raise ValueError('未知共用资料库操作')
