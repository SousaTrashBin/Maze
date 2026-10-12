package sample;
import org.eclipse.microprofile.rest.client.RestClientBuilder;
import java.net.URI;
public class Caller {
 public String fetch(){ return RestClientBuilder.newBuilder().baseUri(URI.create("http://b")).build(PlainPeer.class).fetch(); }
}
