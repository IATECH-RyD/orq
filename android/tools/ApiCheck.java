import java.io.DataInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.stream.Collectors;
import java.util.stream.Stream;

import javax.xml.parsers.SAXParserFactory;

import org.xml.sax.Attributes;
import org.xml.sax.helpers.DefaultHandler;

/**
 * What Android's lint calls NewApi, without lint: the app is compiled against Android 14 but runs
 * from Android 9, and javac does not know the difference. This reads the compiled classes, looks up
 * every platform class, method and field they mention in the SDK's own `api-versions.xml`, and lists
 * the ones that are newer than the minimum.
 *
 * Each of those must sit behind a check of `Build.VERSION.SDK_INT`. This tool cannot see the check,
 * so the ones a person has read and found guarded are written down in `api-guarded.txt`; anything
 * else newer than the minimum fails the build. An entry of that file that no longer matches anything
 * is reported too, so the list does not rot.
 *
 * Run with the JDK alone: java ApiCheck.java <classes dir> <api-versions.xml> <min sdk> <api-guarded.txt>
 */
public final class ApiCheck {
    private static final class Api {
        int since = 1;
        final List<String> supers = new ArrayList<>();
        final Map<String, Integer> members = new HashMap<>();
    }

    private static final Map<String, Api> apis = new HashMap<>();
    /** The app's own classes: what each one extends and implements. A call to an inherited method names the app's class. */
    private static final Map<String, List<String>> own = new HashMap<>();

    public static void main(String[] args) throws Exception {
        if (args.length != 4) {
            System.err.println("uso: java ApiCheck.java <clases> <api-versions.xml> <sdk mínimo> <api-guarded.txt>");
            System.exit(2);
        }
        Path classes = Paths.get(args[0]);
        int min = Integer.parseInt(args[2]);
        Path guardedFile = Paths.get(args[3]);
        load(Paths.get(args[1]));

        Set<String> guarded = new HashSet<>();
        if (Files.isRegularFile(guardedFile)) {
            for (String line : Files.readAllLines(guardedFile, StandardCharsets.UTF_8)) {
                String entry = line.trim();
                if (!entry.isEmpty() && !entry.startsWith("#")) guarded.add(entry);
            }
        }

        Set<String> found = new TreeSet<>();
        List<Path> files;
        try (Stream<Path> walk = Files.walk(classes)) {
            files = walk.filter(p -> p.toString().endsWith(".class")).sorted().collect(Collectors.toList());
        }
        Map<Path, Set<String>> mentioned = new HashMap<>();
        for (Path file : files) mentioned.put(file, references(file));
        for (Path file : files) {
            String user = classes.relativize(file).toString().replace('\\', '/');
            user = user.substring(0, user.length() - ".class".length());
            int dollar = user.indexOf('$');
            String outer = dollar < 0 ? user : user.substring(0, dollar); // lambdas and inner classes count as their file
            for (String reference : mentioned.get(file)) {
                int since = since(reference);
                if (since > min) found.add(outer + " " + reference + " " + since);
            }
        }

        List<String> fresh = new ArrayList<>();
        for (String entry : found) if (!guarded.contains(entry)) fresh.add(entry);
        List<String> stale = new ArrayList<>();
        for (String entry : new TreeSet<>(guarded)) if (!found.contains(entry)) stale.add(entry);

        System.out.println(files.size() + " clases; " + found.size() + " usos de la plataforma posteriores al SDK " + min
            + ", " + (found.size() - fresh.size()) + " de ellos revisados en " + guardedFile.getFileName());
        for (String entry : stale) System.out.println("  ya no se usa (quítalo de la lista): " + entry);
        if (!fresh.isEmpty()) {
            System.out.println("Sin revisar. Cada uno necesita un `if (Build.VERSION.SDK_INT >= N)` alrededor; cuando lo tenga, añade su línea a "
                + guardedFile.getFileName() + ":");
            for (String entry : fresh) System.out.println("  " + entry);
            System.exit(1);
        }
    }

    // ---- api-versions.xml ---------------------------------------------------------------------------

    private static void load(Path xml) throws Exception {
        SAXParserFactory factory = SAXParserFactory.newInstance();
        try (InputStream in = Files.newInputStream(xml)) {
            factory.newSAXParser().parse(in, new DefaultHandler() {
                private Api current;

                @Override
                public void startElement(String uri, String local, String name, Attributes attributes) {
                    String since = attributes.getValue("since");
                    switch (name) {
                        case "class":
                            current = new Api();
                            current.since = number(since, 1);
                            apis.put(attributes.getValue("name"), current);
                            break;
                        case "extends":
                        case "implements":
                            // a parent added later than the class does not make the class's own members newer; what
                            // is inherited through it is looked up in the parent, with the parent's versions
                            if (current != null) current.supers.add(attributes.getValue("name"));
                            break;
                        case "method":
                        case "field":
                            if (current != null) current.members.put(attributes.getValue("name"), number(since, current.since));
                            break;
                        default:
                    }
                }
            });
        }
        if (apis.isEmpty()) throw new IOException("api-versions.xml sin clases");
    }

    private static int number(String text, int otherwise) {
        if (text == null) return otherwise;
        int dot = text.indexOf('.');
        return Integer.parseInt(dot < 0 ? text : text.substring(0, dot));
    }

    /** The first Android that has what `reference` names: `a/b/C` or `a/b/C.member(desc)`. 0 if it is not the platform's. */
    private static int since(String reference) {
        int dot = reference.indexOf('.');
        String owner = dot < 0 ? reference : reference.substring(0, dot);
        Api api = apis.get(owner);
        if (api == null) {
            // a class of the app: what it calls on itself may be inherited from the platform
            return dot < 0 ? 0 : Math.max(0, throughOwn(owner, reference.substring(dot + 1), new HashSet<>()));
        }
        if (dot < 0) return api.since;
        int member = member(owner, reference.substring(dot + 1), new HashSet<>());
        return member < 0 ? api.since : Math.max(api.since, member);
    }

    /** A member named through a class of the app: where the platform declares it, if it does. -1: it is the app's own. */
    private static int throughOwn(String owner, String member, Set<String> seen) {
        List<String> parents = own.get(owner);
        if (parents == null || !seen.add(owner)) return -1;
        int best = -1;
        for (String parent : parents) {
            Api api = apis.get(parent);
            int found = api == null ? throughOwn(parent, member, seen) : member(parent, member, new HashSet<>());
            if (found >= 0 && api != null) found = Math.max(found, api.since);
            if (found >= 0 && (best < 0 || found < best)) best = found;
        }
        return best;
    }

    /** Looks a member up in a class and, if it is not declared there, in what the class inherits from. -1: not found. */
    private static int member(String owner, String member, Set<String> seen) {
        Api api = apis.get(owner);
        if (api == null || !seen.add(owner)) return -1;
        Integer own = api.members.get(member);
        if (own != null) return own;
        int best = -1;
        for (String parent : api.supers) {
            int inherited = member(parent, member, seen);
            if (inherited >= 0 && (best < 0 || inherited < best)) best = inherited;
        }
        return best;
    }

    // ---- class files --------------------------------------------------------------------------------

    /** Every class, method and field a class file mentions in its constant pool. */
    private static Set<String> references(Path file) throws IOException {
        Set<String> out = new TreeSet<>();
        try (DataInputStream in = new DataInputStream(Files.newInputStream(file))) {
            if (in.readInt() != 0xCAFEBABE) throw new IOException("no es una clase: " + file);
            in.readInt(); // minor, major
            int count = in.readUnsignedShort();
            String[] text = new String[count];
            int[] a = new int[count];
            int[] b = new int[count];
            int[] tag = new int[count];
            for (int i = 1; i < count; i++) {
                tag[i] = in.readUnsignedByte();
                switch (tag[i]) {
                    case 1: text[i] = in.readUTF(); break;
                    case 3: case 4: in.readInt(); break;
                    case 5: case 6: in.readLong(); i++; break;
                    case 7: case 8: case 16: case 19: case 20: a[i] = in.readUnsignedShort(); break;
                    case 9: case 10: case 11: case 12: case 17: case 18: a[i] = in.readUnsignedShort(); b[i] = in.readUnsignedShort(); break;
                    case 15: in.readUnsignedByte(); in.readUnsignedShort(); break;
                    default: throw new IOException("constante desconocida " + tag[i] + " en " + file);
                }
            }
            in.readUnsignedShort(); // access flags
            String self = text[a[in.readUnsignedShort()]];
            List<String> parents = new ArrayList<>();
            int parent = in.readUnsignedShort();
            if (parent != 0) parents.add(text[a[parent]]);
            for (int n = in.readUnsignedShort(); n > 0; n--) parents.add(text[a[in.readUnsignedShort()]]);
            own.put(self, parents);
            for (int i = 1; i < count; i++) {
                if (tag[i] == 7) {
                    String name = element(text[a[i]]);
                    if (name != null) out.add(name);
                } else if (tag[i] == 9 || tag[i] == 10 || tag[i] == 11) {
                    String owner = element(text[a[a[i]]]);
                    if (owner == null) continue;
                    String name = text[a[b[i]]];
                    String descriptor = text[b[b[i]]];
                    out.add(owner + "." + (tag[i] == 9 ? name : name + descriptor));
                }
            }
        }
        return out;
    }

    /** The class a constant names: itself, or what an array is made of; null for arrays of primitives. */
    private static String element(String name) {
        if (!name.startsWith("[")) return name;
        int at = name.lastIndexOf('[') + 1;
        return name.charAt(at) == 'L' ? name.substring(at + 1, name.length() - 1) : null;
    }
}
