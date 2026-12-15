SSL 검사(HTTPS 가로채기)를 하는 학교·회사 네트워크에서 docker build 시 pip 가
CERTIFICATE_VERIFY_FAILED 로 실패하면, 그 네트워크의 루트 CA 인증서(PEM)를 이 폴더에
*.crt 로 넣고 다시 빌드하세요. *.crt 는 .gitignore 로 커밋되지 않습니다.
EC2 등 일반 네트워크에서는 비워 두면 됩니다.
