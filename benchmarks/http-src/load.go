// Closed loop. One persistent connection per client, no pipelining.
package main

import (
	"bufio"
	"fmt"
	"io"
	"net"
	"os"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

func main() {
	route := os.Args[1]
	n, _ := strconv.Atoi(os.Args[2])
	duration, _ := strconv.Atoi(os.Args[3])
	stagger := len(os.Args) == 5 && os.Args[4] == "--stagger"
	start := make(chan struct{})
	var ready sync.WaitGroup
	ready.Add(n)
	results := make(chan []int64, n)
	port, path := "19084", "/api/"+route
	if route == "probe" {
		port, path = "19085", "/db/probe"
	}
	req := []byte("GET " + path + " HTTP/1.1\r\nHost: localhost:" + port + "\r\n\r\n")
	var end time.Time
	for i := 0; i < n; i++ {
		// Spread only connection setup. All clients still start together.
		if stagger && i > 0 && i%32 == 0 {
			time.Sleep(5 * time.Millisecond)
		}
		go func() {
			c, err := net.DialTimeout("tcp", "127.0.0.1:"+port, time.Second*3)
			if err != nil {
				panic(err)
			}
			defer c.Close()
			c.SetDeadline(time.Now().Add(time.Duration(duration)*time.Millisecond + 10*time.Second))
			r := bufio.NewReader(c)
			data := make([]int64, 0, 4096)
			var body [2]byte
			for k := 0; ; k++ {
				if k == 1 {
					ready.Done()
					<-start
				}
				t := time.Now()
				if k > 0 && t.After(end) {
					break
				}
				if _, err := c.Write(req); err != nil {
					panic(err)
				}
				line, err := r.ReadString('\n')
				if err != nil || !strings.HasPrefix(line, "HTTP/1.1 200 ") {
					panic(fmt.Sprintf("status %q: %v", line, err))
				}
				length := false
				for {
					line, err = r.ReadString('\n')
					if err != nil {
						panic(err)
					}
					if line == "\r\n" {
						break
					}
					if strings.EqualFold(line, "Content-Length: 2\r\n") {
						length = true
					}
				}
				if _, err := io.ReadFull(r, body[:]); err != nil || !length || string(body[:]) != "ok" {
					panic("bad body")
				}
				if k > 0 {
					data = append(data, time.Since(t).Nanoseconds())
				}
			}
			results <- data
		}()
	}
	ready.Wait()
	t := time.Now()
	end = t.Add(time.Duration(duration) * time.Millisecond)
	close(start)
	var data []int64
	for i := 0; i < n; i++ {
		data = append(data, (<-results)...)
	}
	elapsed := time.Since(t).Seconds()
	sort.Slice(data, func(i, j int) bool { return data[i] < data[j] })
	fmt.Printf("%d %.2f", len(data), float64(len(data))/elapsed)
	for _, p := range []int{50, 95, 99} {
		fmt.Printf(" %.3f", float64(data[len(data)*p/100])/1000)
	}
	fmt.Println()
}
