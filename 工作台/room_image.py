"""Optional, explicit image-to-image rendering. No drawing or credentials go to the browser."""
import base64
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PREFIX = 'data:image/png;base64,'


def render_image(data):
    key = os.getenv('OPENAI_API_KEY')
    if not key:
        raise RuntimeError('工作台尚未配置 OPENAI_API_KEY。仍可导出本地效果图。')
    image = data.get('image') if isinstance(data, dict) else None
    if not isinstance(image, str) or not image.startswith(PREFIX):
        raise ValueError('PNG required')
    raw = base64.b64decode(image[len(PREFIX):], validate=True)
    if not raw.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('Invalid PNG')
    pano = data.get('panorama') is True
    projection = ('Keep the exact 360 by 180 equirectangular panorama, continuous across the horizontal seam. '
                  'The top is ceiling and bottom is floor.' if pano else 'Keep the exact perspective and framing.')
    prompt = ('Photorealistic interior visualization of the supplied 3D view. ' + projection +
              ' Preserve every wall, opening, ceiling, light, furniture placement, camera, aspect ratio and scale. '
              'No new rooms, stairs, glass shower enclosures, people, labels or text. Realistic material textures and soft shadows. '
              + str(data.get('style', ''))[:240])
    body = dict(model=os.getenv('OPENAI_IMAGE_MODEL') or 'gpt-image-2', images=[{'image_url': image}],
                prompt=prompt, size='2048x1024' if pano else '1536x1024', output_format='png', n=1)
    req = Request('https://api.openai.com/v1/images/edits', data=json.dumps(body).encode(),
                  headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    try:
        with urlopen(req, timeout=240) as response:
            b64 = json.load(response)['data'][0]['b64_json']
        if not base64.b64decode(b64, validate=True).startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError
        return {'image': PREFIX + b64}
    except HTTPError as exc:
        hint = {401:'请检查服务端密钥', 403:'请检查图像模型权限', 429:'请检查额度或稍后重试',
                400:'请检查模型、图片与尺寸设置'}.get(exc.code, '请稍后重试')
        raise RuntimeError(f'AI 出图失败（{exc.code}），{hint}。') from exc
    except (URLError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise RuntimeError('未收到有效图片，请检查网络及 API 请求记录，避免重复计费。') from exc
