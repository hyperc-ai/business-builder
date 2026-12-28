# Security

## Report a problem

Please do not open a public issue for a security problem. Use **Security → Report a vulnerability** in this repository, or
write to support@hyperc.com with "Security" in the subject. Say which version you run (**Help, About HyperC Business Builder**; on a Mac in the app's own menu), on which system,
and how to repeat it. Never send your HyperC key, a model provider's key, your vault, or a database of the app.

We fix the newest version only.

## What to expect of this app

- It serves its pages on 127.0.0.1 only. There is no password on them: whoever can use your account on this computer can use
  the app. On Linux and Windows it refuses connections from other accounts of the same computer. On macOS it does not.
- Robots run programs. On Linux with bubblewrap they cannot see your home folder. **On macOS and Windows, and on a Linux
  system that does not allow bubblewrap, a robot can read and change everything your account can.** This is known and stated
  in the README; it is not a vulnerability by itself.
- Keys are kept encrypted in the app's folder, and the key that opens them lies beside them. This protects a copy of the
  database, not a computer somebody else controls.
- A page a robot opens can try to give it instructions. Limits on money and the questions the app asks you are the protection.
  A way around them is a vulnerability: please report it.
