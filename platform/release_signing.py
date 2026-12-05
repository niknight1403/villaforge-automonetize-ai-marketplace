"""Detached Ed25519 signatures for CI release evidence, not production approval.

An independently trusted operator key is required; never trust a public key
downloaded alongside a candidate. CI self-tests use an in-memory ephemeral key.
"""
import argparse
import getpass
import json
import os
import re
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from release_evidence import validate

DOMAIN=b"AutoMonetizeSuite:release-candidate:v1\x00"

def unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key]=value
    return result

def candidate_bytes(path):
    path=Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size>65536:
        raise ValueError("Invalid candidate file")
    return path.read_bytes()

def check_candidate(raw,amd64,arm64,sha,run,attempt,allow_pr=False):
    data=json.loads(raw,object_pairs_hook=unique_object)
    if not isinstance(data,dict):
        raise ValueError("Invalid candidate structure")
    event=data.get("event")
    if event!="push" and not (allow_pr and event=="pull_request"):
        raise ValueError("Only push-run candidates may be operator signed")
    if (data.get("tested_sha"),data.get("run_id"),data.get("run_attempt"))!=(sha,run,attempt):
        raise ValueError("Candidate does not match expected workflow identity")
    archives=data.get("archives_verified")
    if type(archives) is not bool:
        raise ValueError("Invalid archive verification flag")
    rebuilt=validate(amd64,data["jobs"],sha,data["source_head"],run,attempt,event,arm64,archives)
    if data!=rebuilt:
        raise ValueError("Candidate does not match validated evidence")
    return data

def sign(raw,key):
    if not isinstance(key,Ed25519PrivateKey):
        raise ValueError("Ed25519 private key required")
    return key.sign(DOMAIN+raw)

def verify(raw,signature,key):
    if not isinstance(key,Ed25519PublicKey) or len(signature)!=64:
        raise ValueError("Invalid Ed25519 public key or signature")
    try:
        key.verify(signature,DOMAIN+raw)
    except InvalidSignature:
        raise ValueError("Invalid release signature") from None

def self_test(raw):
    key=Ed25519PrivateKey.generate()
    signature=sign(raw,key)
    verify(raw,signature,key.public_key())
    for message,proof,public in (
        (raw+b" ",signature,key.public_key()),
        (raw,bytes([signature[0]^1])+signature[1:],key.public_key()),
        (raw,signature,Ed25519PrivateKey.generate().public_key()),
    ):
        try:
            verify(message,proof,public)
        except ValueError:
            continue
        raise RuntimeError("Signature tampering or wrong key accepted")
    print("REAL_EPHEMERAL_RELEASE_SIGNATURE_GATE=PASS")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("sign","verify","self-test"))
    for name in ("candidate","amd64","arm64","expected-sha","expected-run","expected-attempt"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--key",help="Independent Ed25519 PEM key")
    parser.add_argument("--signature",help="Detached binary signature file")
    parser.add_argument("--prompt-passphrase",action="store_true")
    args=parser.parse_args()
    raw=candidate_bytes(args.candidate)
    if args.action=="self-test":
        if args.key or args.signature or args.prompt_passphrase:
            parser.error("Self-test uses only an ephemeral key")
        check_candidate(raw,args.amd64,args.arm64,args.expected_sha,args.expected_run,args.expected_attempt,True)
        self_test(raw)
        return
    if not args.key or not args.signature:
        parser.error("Independent key and signature path required")
    key_path=Path(args.key)
    signature_path=Path(args.signature)
    if key_path.is_symlink() or not key_path.is_file():
        raise ValueError("Invalid key file")
    if args.action=="sign":
        if os.name!="posix" or key_path.stat().st_mode & 0o077:
            raise ValueError("Private key must be restricted to its owner on POSIX")
        check_candidate(raw,args.amd64,args.arm64,args.expected_sha,args.expected_run,args.expected_attempt)
        password=getpass.getpass("Private key passphrase: ").encode() if args.prompt_passphrase else None
        key=serialization.load_pem_private_key(key_path.read_bytes(),password=password)
        proof=sign(raw,key)
        fd=os.open(signature_path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,"wb") as stream:
            stream.write(proof)
        print("Detached candidate signature created; not production approval")
    else:
        if args.prompt_passphrase:
            parser.error("Verification requires only a public key")
        if signature_path.is_symlink() or not signature_path.is_file() or signature_path.stat().st_size!=64:
            raise ValueError("Invalid signature file")
        key=serialization.load_pem_public_key(key_path.read_bytes())
        verify(raw,signature_path.read_bytes(),key)
        check_candidate(raw,args.amd64,args.arm64,args.expected_sha,args.expected_run,args.expected_attempt)
        print("RELEASE_CANDIDATE_SIGNATURE_VERIFIED; production approval not implied")

if __name__=="__main__":
    main()
