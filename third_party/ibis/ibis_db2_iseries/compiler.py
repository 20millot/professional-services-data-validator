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

import ibis.expr.operations as ops
import sqlalchemy as sa
from sqlalchemy.ext.compiler import compiles

from third_party.ibis.ibis_db2.compiler import Db2Compiler, Db2ExprTranslator


class Utf8ClobCast(sa.sql.expression.ColumnElement):
    inherit_cache = False
    type = sa.Text()

    def __init__(self, value):
        self.value = value


@compiles(Utf8ClobCast)
def _compile_utf8_clob(element, compiler, **kwargs):
    return f"CAST({compiler.process(element.value, **kwargs)} AS CLOB(2G) CCSID 1208)"


def _hashbytes(translator, op):
    if op.how.lower() != "sha256":
        raise NotImplementedError(f"IBM i hash algorithm {op.how!r} is not supported")
    arg = translator.translate(op.arg)
    if op.arg.dtype.is_string():
        arg = Utf8ClobCast(arg)
    return sa.func.lower(sa.func.hex(sa.func.hash_sha256(arg)))


class Db2ISeriesExprTranslator(Db2ExprTranslator):
    _registry = Db2ExprTranslator._registry.copy()
    _registry[ops.HashBytes] = _hashbytes


class Db2ISeriesCompiler(Db2Compiler):
    translator_class = Db2ISeriesExprTranslator
