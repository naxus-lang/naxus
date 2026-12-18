// Minimal HTTP/1.1 fixture for the fixed benchmark requests only.
use std::{
    io::{BufRead, BufReader, Write},
    net::TcpListener,
    thread,
    time::Duration,
};
fn main() {
    for s in TcpListener::bind("127.0.0.1:19084")
        .unwrap()
        .incoming()
        .flatten()
    {
        thread::spawn(move || {
            let mut r = BufReader::new(s);
            let mut line = String::new();
            let mut wait = false;
            loop {
                line.clear();
                if r.read_line(&mut line).unwrap_or(0) == 0 {
                    break;
                }
                if line.starts_with("GET ") {
                    wait = line.starts_with("GET /api/wait ");
                }
                if line == "\r\n" {
                    if wait {
                        thread::sleep(Duration::from_millis(10));
                    }
                    if r.get_mut().write_all(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nok").is_err(){break}
                }
            }
        });
    }
}
