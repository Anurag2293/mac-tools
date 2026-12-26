package com.anurag.ferry;

import java.net.URI;

/** Plays the phone with the app's real WsClient and RelaySession: returns every frame it gets. */
public class EchoPhone {
    public static void main(String[] a) throws Exception {
        try (WsClient w = new WsClient(URI.create(a[0] + "/phone"), RelaySession.auth(a[1]), 10000)) {
            w.setReadTimeout(30000);
            w.send("ping");
            RelaySession s = null;
            while (true) {
                Object m = w.read();
                if ("up".equals(m)) {
                    s = new RelaySession(a[1], "phone");
                    w.send(s.hello("{\"n\":\"" + s.mine + "\",\"model\":\"java\",\"app\":1}"));
                } else if (m instanceof byte[]) {
                    byte[] b = (byte[]) m;
                    if (b[0] == RelaySession.HELLO) {
                        s.begin(s.openHello(b).replaceAll(".*\"n\": *\"([0-9a-f]+)\".*", "$1"));
                        continue;
                    }
                    byte[] f = s.open(b);
                    if (f != null) for (byte[] p : s.seal(f)) w.send(p);
                }
            }
        }
    }
}
