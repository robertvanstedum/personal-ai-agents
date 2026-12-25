FROM minimoi-hotfix/dev-scheduler:654f5e5d-partners AS cos
FROM minimoi-staging/foundation43-tests:1991fdba6fa1
COPY --from=cos /usr/local/lib/python3.12/site-packages/ /opt/cosdeps/
COPY wheel/*.whl /opt/wheel/
RUN python -m pip install --no-index --no-deps --no-cache-dir /opt/wheel/*.whl
WORKDIR /review
COPY source/core core
COPY source/domains domains
COPY source/minimoi_portal minimoi_portal
COPY source/contracts contracts
COPY source/services services
COPY source/utils utils
COPY source/tests tests
COPY staging /review/staging
ENV PYTHONPATH=/review:/opt/cosdeps DISABLE_TELEGRAM_POLL=1 HOME=/tmp PYTHONDONTWRITEBYTECODE=1
USER 10043:10043
ENTRYPOINT ["python","-B"]
CMD ["staging/service.py"]
