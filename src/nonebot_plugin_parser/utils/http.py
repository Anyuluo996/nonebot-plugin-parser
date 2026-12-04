"""httpx 客户端的统一出口。

插件里 httpx 客户端有三种生命周期并存（每次请求新建、模块级长驻、按事件循环复用），
构造参数散落在各处，容易漏掉项目约定的两项：

- ``trust_env=False``：国内平台默认直连，不被容器层 ``HTTP_PROXY`` / ``HTTPS_PROXY``
  环境变量错误地经代理；需要代理的平台（境外）显式传 ``proxy``；
- ``verify``：默认跟随 ``parser_verify_ssl``。

经本函数创建即可把这两项约定收敛到一处。存量调用点先收敛 ``BaseParser.request`` /
短链重定向、失败上报、QQ 音乐增强引擎四处；``X`` 客户端是**有意**的例外 —— 境外
平台，未配置 ``parser_proxy`` 的用户依赖环境代理，保持 httpx 的默认行为。
"""

from typing import Any

import httpx

from ..config import pconfig


def new_client(
    *,
    headers: dict[str, str] | None = None,
    timeout: Any = None,
    proxy: Any | None = None,
    verify: bool | None = None,
    trust_env: bool = False,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """创建 ``httpx.AsyncClient``：默认不读环境代理，证书校验跟随配置。

    ``proxy`` / ``headers`` / ``timeout`` 为 None 时不传（不是显式传 ``None``），与此前
    各调用点传给 httpx 的参数一致；其余关键字参数（cookies / follow_redirects）原样透传。
    """
    client_kwargs: dict[str, Any] = {
        "trust_env": trust_env,
        "verify": pconfig.verify_ssl if verify is None else verify,
    }
    if headers is not None:
        client_kwargs["headers"] = headers
    if timeout is not None:
        client_kwargs["timeout"] = timeout
    if proxy is not None:
        client_kwargs["proxy"] = proxy
    client_kwargs.update(kwargs)
    return httpx.AsyncClient(**client_kwargs)
