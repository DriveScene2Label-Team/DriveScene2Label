package com.example.demo.nuscenes.service;

import jakarta.servlet.http.HttpServletRequest;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;

@Service
public class UploadUsage {
 public record Usage(long usedBytes, long reservedBytes, long limitBytes) {}
 private final JdbcClient jdbc;
 private final boolean proxy;
 private final long limit;
 public UploadUsage(JdbcClient jdbc, @Value("${uploads.auth-proxy:false}") boolean proxy,
                    @Value("${uploads.user-limit-bytes:20000000000}") long limit) {
  this.jdbc=jdbc; this.proxy=proxy; this.limit=limit;
 }
 public String owner(HttpServletRequest request) {
  if(!proxy) return "local";
  // The private Spring ingress trusts oauth2-proxy to strip and replace this header.
  String user=request.getHeader("X-Forwarded-User");
  return user==null || user.isBlank() ? "internal" : "user:"+user;
 }
 public Usage usage(String owner) {
  return jdbc.sql("""
    SELECT COALESCE(sum(size_bytes) FILTER (WHERE status='COMPLETED'),0)::bigint AS used_bytes,
           COALESCE(sum(size_bytes) FILTER (WHERE status IN ('RECEIVING','QUEUED','PROCESSING')),0)::bigint AS reserved_bytes,
           CAST(:limit AS bigint) AS limit_bytes FROM dataset_upload_session WHERE owner_id=:owner
    """).param("owner",owner).param("limit",limit).query(Usage.class).single();
 }
 private void lock(String owner) {
  jdbc.sql("SELECT pg_advisory_xact_lock(hashtextextended(:owner,42))").param("owner",owner)
      .query((rs,n)->true).single();
 }
 private void checkSpace(String owner,long size) {
  var usage=usage(owner);
  if(size>limit-usage.usedBytes()-usage.reservedBytes())
   throw new ResponseStatusException(HttpStatus.PAYLOAD_TOO_LARGE,"계정 저장 공간이 부족합니다. 데이터셋을 삭제한 뒤 다시 시도해 주세요.");
 }
 @Transactional
 public UUID reserve(String owner,String filename,long size,boolean direct) {
  lock(owner);
  // A synchronous import can commit before the HTTP process records its receipt.
  jdbc.sql("""
    UPDATE dataset_upload_session s SET status='COMPLETED',dataset_id=d.id,received_bytes=s.size_bytes,updated_at=now()
    FROM dataset d WHERE s.owner_id=:owner AND s.direct_upload AND s.status<>'COMPLETED'
      AND d.storage_key='uploads' AND d.root_relative_path=s.id::text
    """).param("owner",owner).update();
  // Retire abandoned transfers atomically before creating a new reservation.
  jdbc.sql("""
    UPDATE dataset_upload_session SET status='FAILED',error_message='오래된 업로드입니다. 파일을 다시 선택해 주세요.'
    WHERE owner_id=:owner AND (status='RECEIVING' OR (direct_upload AND status='PROCESSING'))
      AND updated_at<now()-interval '24 hours'
    """).param("owner",owner).update();
  checkSpace(owner,size);
  UUID id=UUID.randomUUID();
  jdbc.sql("""
    INSERT INTO dataset_upload_session(id,owner_id,filename,size_bytes,status,direct_upload)
    VALUES(:id,:owner,:filename,:size,:status,:direct)
    """).param("id",id).param("owner",owner).param("filename",filename).param("size",size)
      .param("status",direct?"PROCESSING":"RECEIVING").param("direct",direct).update();
  return id;
 }
 public void checkRetry(UUID id,long size) {
  var owner=jdbc.sql("SELECT owner_id FROM dataset_upload_session WHERE id=:id AND owner_id IS NOT NULL")
      .param("id",id).query(String.class).optional();
  owner.ifPresent(value->{ lock(value); checkSpace(value,size); });
 }
 public void checkSession(UUID id,String owner) {
  boolean visible=jdbc.sql("""
    SELECT EXISTS(SELECT 1 FROM dataset_upload_session WHERE id=:id AND NOT direct_upload
      AND (owner_id=:owner OR owner_id IS NULL))
    """).param("id",id).param("owner",owner).query(Boolean.class).single();
  if(!visible) throw new ResponseStatusException(HttpStatus.NOT_FOUND,"업로드 세션을 찾을 수 없습니다.");
 }
 public void finishDirect(UUID id,long dataset) {
  jdbc.sql("UPDATE dataset_upload_session SET status='COMPLETED',dataset_id=:d,received_bytes=size_bytes,updated_at=now() WHERE id=:id")
      .param("d",dataset).param("id",id).update();
 }
 public void failDirect(UUID id) {
  jdbc.sql("UPDATE dataset_upload_session SET status='FAILED',updated_at=now() WHERE id=:id").param("id",id).update();
 }
}
