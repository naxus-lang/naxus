// Minimal HTTP/1.1 fixture for the fixed benchmark requests only.
#include <arpa/inet.h>
#include <chrono>
#include <string>
#include <thread>
#include <unistd.h>
void run(int fd) {
  char buf[1024];
  constexpr char response[] =
      "HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: "
      "2\r\nConnection: keep-alive\r\n\r\nok";
  std::string req;
  while (true) {
    auto n = read(fd, buf, sizeof buf);
    if (n <= 0)
      break;
    req.append(buf, n);
    if (req.size() > 4096)
      break;
    if (!req.ends_with("\r\n\r\n"))
      continue;
    if (req.starts_with("GET /api/wait "))
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    if (write(fd, response, sizeof response - 1) != sizeof response - 1)
      break;
    req.clear();
  }
  close(fd);
}
int main() {
  int fd = socket(AF_INET, SOCK_STREAM, 0), yes = 1;
  setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof yes);
  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_port = htons(19084);
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  if (bind(fd, (sockaddr *)&addr, sizeof addr) || listen(fd, 256))
    return 1;
  while (true) {
    int c = accept(fd, nullptr, nullptr);
    if (c >= 0)
      std::thread(run, c).detach();
  }
}
