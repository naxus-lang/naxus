"""Exercise the public packages via the CLI, including invalid compositions."""
from pathlib import Path
from shutil import copytree
from subprocess import run
from tempfile import TemporaryDirectory
from split_build import runtime_links

compiler = 'target/debug/naxus'
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    for folder in ('packages', 'stdlib'):
        copytree(folder, root/folder)
    ir = root/'test.ll'
    for project in ('web', 'web-pg'):
        copytree('examples/'+project, root/project)

    def compile_app(project='web', diagnostic=None):
        result = run([compiler, 'compile', root/project/'main.nx', '-o', ir], text=True, capture_output=True)
        if diagnostic:
            assert result.returncode and diagnostic in result.stderr, result.stderr
        else:
            assert result.returncode == 0, result.stderr
            run(['llvm-as', ir, '-o', '/dev/null'], check=True)
            return ' '.join(map(str, runtime_links([ir])))

    def reject(file, before, after, diagnostic):
        src = root/'web'/file
        old = src.read_text()
        assert before in old
        try:
            updated = old.replace(before, after)
            if before == 'HttpConnectionScope':
                updated = updated.replace('http-connection-scope', 'http-request-scope')
            src.write_text(updated)
            compile_app(diagnostic=diagnostic)
        finally:
            src.write_text(old)

    links = compile_app()
    assert '-DNX_WEB_POOL' not in links and '-lssl' not in links and '-DNX_WS_BINARY' in links and '-lcrypto' in links and '-lpq' not in links
    feed = root/'web/feed-controller.nx'
    full = feed.read_text()
    feed.write_text(full[:full.index('  @WebSocket("/binary")')] + full[full.index('  @WebSocket("/echo")'):])
    assert '-DNX_WS_BINARY' not in compile_app()
    feed.write_text(full)
    links = compile_app('web-pg')
    assert '-DNX_WEB_POOL' in links and '-lcrypto' not in links and '-lpq' in links and 'naxus_sse' not in links
    reject('feed-controller.nx', 'sendBytes(message.bytes)', 'sendBytes("text")', '型が合いません')
    reject('feed-controller.nx', 'sendBytes(message.bytes)', 'send(message.bytes)', '型が合いません')
    reject('api-controller.nx', '@Scoped(HttpRequestScope)', '', '可変フィールド')
    reject('api-controller.nx', '"/wait"', '"/health"', 'ルートが重複')
    reject('feed-controller.nx', 'HttpConnectionScope', 'HttpRequestScope', 'スコープが一致')
    reject('api-controller.nx', 'return Http.ok("ok");', 'Kv.set("a","b");return Http.ok("ok");', '共有 Kv')
    reject('web-module.nx', 'provideHttp(HttpConfig)', 'provideHttp(HttpConfig), provideHttp(HttpConfig)', '設定が重複')
    reject('web-module.nx', 'provideHttp(HttpConfig)', 'unknown(HttpConfig)', '未定義の構成関数')
    reject('main.nx', 'return this.server.listen(19084);', 'return 0.0;', 'listen が必要')
    reject('main.nx', 'imports:', 'unknown:', '設定項目')
    for example in ('bench', 'http', 'reactive'):
        run([compiler, 'compile', Path('examples')/example/'main.nx', '-o', ir], check=True)
        links = ' '.join(map(str, runtime_links([ir])))
        assert all(x not in links for x in ('-DNX_WEB', 'naxus_ws.c', 'naxus_sse.c', '-lssl', '-lcrypto', '-lpq'))
        assert '@nx_web_' not in ir.read_text()
    print('M24 composition, diagnostics, IR and optional links OK')
