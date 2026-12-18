package main

import (
	"net/http"
	"time"
)

func main() {
	panic(http.ListenAndServe("127.0.0.1:19084", http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/wait" {
			time.Sleep(10 * time.Millisecond)
		}
		w.Header().Set("Content-Type", "text/plain")
		w.Write([]byte("ok"))
	})))
}
