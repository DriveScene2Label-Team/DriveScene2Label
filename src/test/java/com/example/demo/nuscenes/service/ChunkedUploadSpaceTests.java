package com.example.demo.nuscenes.service;

import org.junit.jupiter.api.Test;
import static org.assertj.core.api.Assertions.assertThat;

class ChunkedUploadSpaceTests {
 private static final long MIB=1024L*1024;
 private static final long ZIP_BYTES=42_095_412;

 @Test void defaultReservesTwoCopiesPlusNineGiB() {
  long minimum=2*ZIP_BYTES+9*1024*MIB;
  assertThat(ChunkedDatasetUploadService.hasUploadSpace(minimum,ZIP_BYTES,8*1024*MIB,1024*MIB)).isTrue();
  assertThat(ChunkedDatasetUploadService.hasUploadSpace(minimum-1,ZIP_BYTES,8*1024*MIB,1024*MIB)).isFalse();
 }
 @Test void localHeadroomFollowsTheConfiguredExtractionLimit() {
  long minimum=2*ZIP_BYTES+512*MIB+256*MIB;
  assertThat(ChunkedDatasetUploadService.hasUploadSpace(minimum,ZIP_BYTES,512*MIB,256*MIB)).isTrue();
  assertThat(ChunkedDatasetUploadService.hasUploadSpace(minimum-1,ZIP_BYTES,512*MIB,256*MIB)).isFalse();
 }
 @Test void excessiveConfiguredLimitsCannotWrapTheCheck() {
  assertThat(ChunkedDatasetUploadService.hasUploadSpace(Long.MAX_VALUE,ZIP_BYTES,Long.MAX_VALUE,1024*MIB)).isFalse();
 }
}
