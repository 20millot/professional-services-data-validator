# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import json
from typing import Optional

from third_party.ibis.ibis_db2_iseries import Backend


def db2_iseries_connect(
    host: Optional[str] = None,
    dsn: Optional[str] = None,
    user: Optional[str] = None,
    password: Optional[str] = None,
    database: Optional[str] = None,
    odbc_driver: Optional[str] = None,
    connect_args: Optional[str] = None,
):
    options = (
        json.loads(connect_args) if isinstance(connect_args, str) else connect_args
    )
    backend = Backend()
    backend.do_connect(
        host=host,
        dsn=dsn,
        user=user,
        password=password,
        database=database,
        odbc_driver=odbc_driver,
        connect_args=options,
    )
    return backend
