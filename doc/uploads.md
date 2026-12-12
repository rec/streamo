# Collect and review audience photos

Host `web/foto.php` on an HTTPS server with PHP `fileinfo` and uploads
of at least 8 MiB. Set `STREAMO_IMAGE_DATA_DIR` to a private, writable
folder outside the web root and `STREAMO_IMAGE_TOKEN` to a random token
of at least 20 characters in PHP-FPM.

Put the first two settings at the top of your config and add the feed
table with your URL and token.

```toml
image_interval = 30
image_approval_required = true

[image_feed]
url = "https://example.com/foto.php"
token = "replace-with-the-room-token"
```

Share `https://example.com/foto.php?token=ROOM_TOKEN` with attendees.
Anyone with the link can upload. Use a fresh folder and token for each
show. Changing only the token can fetch old photos again.

## Review before display

Keep `images/incoming/` out of the trusted folder list. Review runs on the
streamO desktop while previewing or streaming. In a Python prompt in the
activated environment, list the photos.

```python
from reccy.protocol.rpc import Client
from streamo.config import Streamo

client = Client(Streamo.model_construct().control_endpoint)
client.call("image_queue")
```

Use an ID from the queue and inspect the picture.

```python
from base64 import b64decode
from io import BytesIO
from PIL import Image

photo = client.call("image_preview", id="incoming/photo.jpg")
Image.open(BytesIO(b64decode(photo["data_url"].split(",")[1]))).show()
```

Choose `approved` or `rejected`. If the file changed, preview it again.

```python
client.call("image_review", id=photo["id"],
            revision=photo["revision"], decision="approved")
```
