FROM attest-base-observe:1 AS wheels
COPY . /opt/wheels/
RUN python3 -I -m pip install --no-index --disable-pip-version-check --no-compile --no-deps --target=/opt/testadd --ignore-installed --only-binary=:all: /opt/wheels/*.whl
FROM attest-base-observe:1
COPY --from=wheels /opt/testadd /usr/local/lib/python3.13/site-packages/
