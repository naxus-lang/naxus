declare function require(name: string): any;
require("node:http").createServer((req: {url: string}, res: any) => {
  const respond = () => {
    res.writeHead(200, {"Content-Length": "2", "Content-Type": "text/plain"});
    res.end("ok");
  };
  if (req.url === "/api/wait") setTimeout(respond, 10);
  else respond();
}).listen(19084, "127.0.0.1");
