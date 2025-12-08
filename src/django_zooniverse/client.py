from django.conf import settings

import time

from requests.exceptions import ProxyError, JSONDecodeError, ConnectionError
from panoptes_client.panoptes import PanoptesAPIException

from panoptes_client import *

MAX_ATTEMPTS = 5

for attempt in range(MAX_ATTEMPTS):
    try:
        if (
            settings.ZOONIVERSE_CLIENT_ID
            and settings.ZOONIVERSE_CLIENT_SECRET
            and not Panoptes.client().logged_in
        ):
            Panoptes.connect(
                client_id=settings.ZOONIVERSE_CLIENT_ID,
                client_secret=settings.ZOONIVERSE_CLIENT_SECRET,
            )

        project = Project(settings.ZOONIVERSE_PROJECT_ID)
        workflow = Workflow(settings.ZOONIVERSE_WORKFLOW_ID)
        break
    except (PanoptesAPIException, JSONDecodeError, ProxyError, ConnectionError):
        if attempt == MAX_ATTEMPTS - 1:
            raise
        time.sleep(attempt * 10)


def network_retry(f, *args, **kwargs):
    final_e = None
    for _ in range(10):
        try:
            return f(*args, **kwargs)
        except (ProxyError, ConnectionError, PanoptesAPIException) as e:
            final_e = e
            time.sleep(5)
    if final_e is not None:
        raise final_e
