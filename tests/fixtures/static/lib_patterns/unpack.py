import re
import tarfile

WORDS = re.compile(r"^(\w+)+$")
PLAIN = re.compile(r"^\w+$")


def unpack(path, dest):
    with tarfile.open(path) as archive:
        archive.extractall(dest)


def unpack_safe(path, dest):
    with tarfile.open(path) as archive:
        archive.extractall(dest, filter="data")
